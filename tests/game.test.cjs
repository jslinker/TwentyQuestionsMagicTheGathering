const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { test } = require('node:test');
const vm = require('node:vm');

const html = readFileSync(require('node:path').join(__dirname, '../index.html'), 'utf8');
const script = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)][0][1];
const tree = {
    question: 'First question?',
    yes: { question: 'Second question?', yes: { card_name: 'Alpha' }, no: { card_name: 'Beta' } },
    no: { remainingPossibleCardNames: ['Gamma', 'Delta'] },
};

// Run the actual page script with a minimal DOM and deterministic game data.
async function loadGame(data = tree, version = 'v2', reducedMotion = false) {
    const requestedAssets = [];
    const timers = new Map();
    let timerId = 0;
    function element(classes = '') {
        const classNames = new Set(classes.split(/\s+/));
        const listeners = {};
        return {
            classList: {
                add: name => classNames.add(name),
                remove: name => classNames.delete(name),
                contains: name => classNames.has(name),
                toggle(name, force) { force ? classNames.add(name) : classNames.delete(name); },
            },
            children: [], textContent: '', style: {}, disabled: false,
            set innerHTML(value) { this.children = []; },
            appendChild(child) { this.children.push(child); },
            addEventListener(name, callback) { listeners[name] = callback; },
            change() { return listeners.change(); },
            click() {
                assert.equal(this.disabled, false, 'Cannot click a disabled button');
                return listeners.click();
            },
        };
    }
    const elements = {};
    for (const match of html.matchAll(/<[^>]+\bid="([^"]+)"[^>]*>/g)) {
        elements[match[1]] = element(match[0].match(/class="([^"]*)"/)?.[1]);
    }
    assert.equal(html.match(/<option value="([^"]+)" selected>/)[1], 'v2');
    elements['game-version'].value = version;
    vm.runInNewContext(script, {
        document: {
            getElementById: id => { assert.ok(elements[id], `Missing element: ${id}`); return elements[id]; },
            createElement: () => element(),
            addEventListener: (name, callback) => callback(),
        },
        fetch: async url => {
            requestedAssets.push(url);
            return { ok: true, json: async () => url.startsWith('decision-tree') ? data : [] };
        },
        console: { log() {}, error: console.error },
        window: { matchMedia: () => ({ matches: reducedMotion }) },
        setTimeout: callback => { timers.set(++timerId, callback); return timerId; },
        clearTimeout: id => timers.delete(id),
    });
    await new Promise(resolve => setImmediate(resolve));
    return {
        elements,
        flushTimers() {
            while (timers.size) {
                const [id, callback] = timers.entries().next().value;
                timers.delete(id);
                callback();
            }
        },
        requestedAssets,
        click: id => elements[id].click(),
        visible: id => !elements[id].classList.contains('hidden'),
        text: id => elements[id].textContent,
    };
}

test('V2 defaults, counts the current route, and goes back from a final guess', async () => {
    const game = await loadGame();
    assert.equal(game.elements['game-version'].value, 'v2');
    assert.ok(game.visible('game-intro'));
    game.click('start-button');
    assert.ok(!game.visible('game-intro'));
    assert.equal(game.elements['back-button'].disabled, true);
    game.click('yes-button');
    game.click('yes-button');
    assert.ok(game.visible('guess-screen'));
    assert.ok(!game.visible('game-intro'));
    assert.equal(game.text('guess-count'), 'Total guesses: 3 (2 questions + final guess)');
    assert.ok(game.visible('guess-back-button'));
    game.click('guess-back-button');
    assert.ok(game.visible('game-screen'));
    assert.ok(!game.visible('guess-screen'));
    assert.equal(game.text('question-text'), 'Second question?');
    game.click('back-button');
    game.click('no-button');
    assert.equal(game.text('guess-count'), 'Total guesses: 2 (1 question + final guess)');
});

for (const outcome of ['correct-button', 'incorrect-button']) {
    test(`V2 goes back from ${outcome} results and resets on replay`, async () => {
        const game = await loadGame();
        game.click('start-button');
        game.click('yes-button');
        game.click('no-button');
        game.click(outcome);
        assert.ok(game.visible('result-screen'));
        assert.ok(!game.visible('game-intro'));
        assert.equal(game.text('result-count'), 'Total guesses: 3 (2 questions + final guess)');
        game.click('result-back-button');
        assert.ok(game.visible('game-screen'));
        assert.equal(game.text('question-text'), 'Second question?');
        game.click('yes-button');
        game.click(outcome);
        game.click('play-again-button');
        assert.equal(game.text('question-text'), 'First question?');
        assert.equal(game.elements['back-button'].disabled, true);
        game.click('no-button');
        assert.equal(game.text('guess-count'), 'Total guesses: 2 (1 question + final guess)');
    });
}

test('V2 supports going back after selecting a card from multiple candidates', async () => {
    const game = await loadGame();
    game.click('start-button');
    game.click('no-button');
    game.elements['possible-guesses-container'].children[0].click();
    assert.equal(game.text('final-card-name-result'), 'Gamma');
    assert.ok(game.visible('result-count'));
    game.click('result-back-button');
    assert.ok(game.visible('game-screen'));
    assert.equal(game.text('question-text'), 'First question?');
});

test('V1 retains the original final guess and result controls', async () => {
    const game = await loadGame(tree, 'v1');
    game.click('start-button');
    game.click('yes-button');
    game.click('yes-button');
    assert.ok(game.visible('guess-screen'));
    assert.ok(!game.visible('guess-count'));
    assert.ok(!game.visible('guess-back-button'));
    game.click('correct-button');
    assert.ok(game.visible('result-screen'));
    assert.ok(!game.visible('result-count'));
    assert.ok(!game.visible('result-back-button'));
});

test('a root card guess counts once and has no earlier question', async () => {
    const game = await loadGame({ card_name: 'Alpha' });
    game.click('start-button');
    assert.equal(game.text('guess-count'), 'Total guesses: 1 (0 questions + final guess)');
    assert.equal(game.elements['guess-back-button'].disabled, true);
    game.click('correct-button');
    assert.equal(game.elements['result-back-button'].disabled, true);
});

const clarifiedTree = {
    question: 'Does its rules text contain an activated ability with a colon?',
    yes: {
        question: 'Does its color identity contain exactly one color?',
        yes: {
            question: 'Does its front creature face have power 1?',
            yes: tree,
            no: { card_name: 'Forest' },
        },
        no: { card_name: 'Alpha' },
    },
    no: { card_name: 'Beta' },
};

test('V2 shows question guidance and clears it on unrelated questions', async () => {
    const game = await loadGame(clarifiedTree);
    game.click('start-button');
    assert.ok(game.visible('question-subtitle'));
    assert.equal(game.text('question-subtitle'), "Basic lands have an activated ability, even though it's rarely printed on the card.");
    game.click('yes-button');
    assert.match(game.text('question-subtitle'), /mana cost and rules text on both faces/);
    assert.match(game.text('question-subtitle'), /Ignore reminder text/);
    game.click('yes-button');
    assert.equal(game.text('question-text'), 'Is it a creature, and does it have a power of 1?');
    assert.equal(game.text('question-subtitle'), 'If it has 2 faces, use the power of the front face.');
    game.click('yes-button');
    assert.equal(game.text('question-subtitle'), '');
    assert.ok(!game.visible('question-subtitle'));
    game.click('back-button');
    assert.equal(game.text('question-subtitle'), 'If it has 2 faces, use the power of the front face.');
});

test('pool-specific keyword and type combinations explain how to answer', async () => {
    for (const question of [
        'Does it have all of these keywords: Flying and Haste?',
        'Does it have at least one of these types/supertypes: Artifact or Creature?',
        'Does it have all of these subtypes: Elf and Warrior?',
    ]) {
        const game = await loadGame({ question, yes: { card_name: 'Alpha' }, no: { card_name: 'Beta' } });
        game.click('start-button');
        assert.match(game.text('question-subtitle'), /requires every listed property/);
        assert.match(game.text('question-subtitle'), /Other properties may also be present/);
        assert.match(game.text('question-subtitle'), question.includes('keywords:') ? /keywords granted/ : /own type lines/);
    }
});

test('all color identity questions get V2 guidance', async () => {
    const packagedTree = JSON.parse(readFileSync(require('node:path').join(__dirname, '../decision-tree.json'), 'utf8'));
    const questions = new Set();
    function visit(node) {
        if (node.question?.toLowerCase().includes('color identity')) questions.add(node.question);
        if (node.yes) visit(node.yes);
        if (node.no) visit(node.no);
    }
    visit(packagedTree);
    assert.ok(questions.size > 1);
    for (const question of questions) {
        const game = await loadGame({ question, yes: { card_name: 'Alpha' }, no: { card_name: 'Beta' } });
        game.click('start-button');
        assert.equal(game.text('question-text'), question);
        assert.ok(game.visible('question-subtitle'));
        assert.match(game.text('question-subtitle'), /Forest adds green/);
    }
});

test('all 34 new questions have focused V2 guidance and keep V1 guidance hidden', async () => {
    const cases = [
        ...['mana', 'white mana', 'blue mana', 'black mana', 'red mana', 'green mana', 'colorless mana']
            .map(mana => [`Can it add ${mana}?`, /Paying mana first still counts/]),
        ['Does its mana text use “any color” wording?', /Restrictions.*still count/],
        ['Does its mana text say “any type”?', /type can include colorless/],
        ["Does it add mana based on your commander's color identity?", /not the current game state/],
        ['Does its mana text use X, “for each,” or “equal to”?', /asks about the wording/],
        ['Does it have an activated ability that costs mana?', /\{0\} and \{T\} alone don't count/],
        ['Does an activated ability have {T} in its cost?', /tap symbol after the colon/],
        ['Does an activated ability cost life?', /Life lost when the ability resolves doesn't count/],
        ['Do you discard a card to activate an ability?', /Discarding as part of the effect doesn't count/],
        ['Do you sacrifice something to activate an ability?', /Sacrificing as part of the effect doesn't count/],
        ...[1, 2, 3, 4, 5, 6].map(n => [`Does it say to add exactly ${n} mana?`, /Don't subtract activation costs/]),
        ['Does it say to add at least 3 mana?', /Don't subtract activation costs/],
        ['Does an activated ability cost no mana?', /Tapping, life, discarding, or sacrificing can still be required/],
        ...[1, 2, 3, 4, 5, 6].map(n => [`Does an activated ability cost exactly ${n} mana?`, /Don't count the casting cost/]),
        ...[1, 2, 3].map(n => [`Does its rules text show exactly ${n} activated ${n === 1 ? 'ability' : 'abilities'}?`, /colon form is shown/]),
        ['Does its rules text show at least 4 activated abilities?', /colon form is shown/],
    ];
    assert.equal(new Set(cases.map(([q]) => q)).size, 34);
    for (const [question, expected] of cases) {
        const data = { question, yes: { card_name: 'Alpha' }, no: { card_name: 'Beta' } };
        const v2 = await loadGame(data);
        v2.click('start-button');
        assert.match(v2.text('question-subtitle'), expected);
        const v1 = await loadGame(data, 'v1');
        v1.click('start-button');
        assert.ok(!v1.visible('question-subtitle'));
    }
});

test('V1 keeps original wording and hides every V2 subtitle', async () => {
    const game = await loadGame(clarifiedTree, 'v1');
    game.click('start-button');
    for (let step = 0; step < 3; step++) {
        assert.ok(!game.visible('question-subtitle'));
        assert.equal(game.text('question-subtitle'), '');
        if (step < 2) game.click('yes-button');
    }
    assert.equal(game.text('question-text'), 'Does its front creature face have power 1?');
});

test('V2 explains stat changes separately from counters, printed stats and base stats', async () => {
    const questions = [
        'Does it give a power or toughness bonus or penalty?',
        'Does it give a power bonus?', 'Does it give a toughness penalty?',
        'Does it give +2 power?', 'Does it give -1 toughness?', 'Does it give +2/+2?',
        'Does a power or toughness change use X, Y, or Z?',
        'Does one of its effects change only power?', 'Does one of its effects change only toughness?',
        'Does it show the same change to power and toughness?',
    ];
    for (const question of questions) {
        const game = await loadGame({question, yes: {card_name: 'Alpha'}, no: {card_name: 'Beta'}});
        game.click('start-button');
        assert.match(game.text('question-subtitle'), /Counters, printed stats, and setting new base stats don't count/);
        assert.match(game.text('question-subtitle'), /don't add bonuses together or multiply/);
        assert.match(game.text('question-subtitle'), /every face/);
    }
});

test('V2 explains value groups, parity, hybrid colors and separate faces', async () => {
    for (const [question,pattern] of [
        ['Is its mana value 1, 3, or 5?',/fractional value is neither/],
        ['Is its mana value odd?',/Zero is even/],
        ['Does its mana cost include blue and green?',/Check faces separately/],
        ['Does its mana cost contain blue and green, with no other colors?',/Count both colors of a hybrid symbol/],
    ]) {
        const game=await loadGame({question,yes:{card_name:'Alpha'},no:{card_name:'Beta'}});
        game.click('start-button');
        assert.match(game.text('question-subtitle'),pattern);
    }
});

test('V2 shows the remaining pool at every step, including backtracking and final guesses', async () => {
    const game = await loadGame();
    assert.ok(!game.visible('pool-count'));
    game.click('start-button');
    assert.equal(game.text('pool-count'), '4 cards remaining');
    game.click('yes-button');
    assert.equal(game.text('pool-count'), '2 cards remaining');
    game.click('yes-button');
    assert.equal(game.text('pool-count'), '1 card remaining');
    game.click('correct-button');
    assert.equal(game.text('pool-count'), '1 card remaining');
    game.click('result-back-button');
    assert.equal(game.text('pool-count'), '2 cards remaining');
    game.click('back-button');
    assert.equal(game.text('pool-count'), '4 cards remaining');
    game.click('no-button');
    assert.equal(game.text('pool-count'), '2 cards remaining');
});

test('V1 and V2 load separate card data and decision trees', async () => {
    const v1 = await loadGame(tree, 'v1');
    assert.deepEqual(v1.requestedAssets, ['decision-tree.json', 'card-data.json']);
    v1.click('start-button');
    assert.ok(!v1.visible('pool-count'));
    const v2 = await loadGame();
    assert.deepEqual(v2.requestedAssets, ['decision-tree-v2.json', 'card-data-v2.json']);
    v2.elements['game-version'].value = 'v1';
    await v2.elements['game-version'].change();
    assert.deepEqual(v2.requestedAssets.slice(-2), ['decision-tree.json', 'card-data.json']);
    assert.equal(v2.elements['start-button'].disabled, false);
});

test('V2 explains card color separately from color identity', async () => {
    const game = await loadGame({ question: 'Is the card itself colorless?', yes: tree, no: tree });
    game.click('start-button');
    assert.ok(game.visible('question-subtitle'));
    assert.match(game.text('question-subtitle'), /Basic lands are colorless/);
    assert.match(game.text('question-subtitle'), /mana cost, a color indicator/);
    assert.match(game.text('question-subtitle'), /use the front face/);
});

const flavoredTree = () => ({
    ...tree,
    yes: { ...tree.yes, flavor: { kind: 'difficult', text: 'Oh, this is hard.' } },
    no: { ...tree.no, flavor: { kind: 'milestone', text: "I think I've got you." } },
});

test('generated flavor pauses answers, then reveals the next question or final guess', async () => {
    const game = await loadGame(flavoredTree());
    game.click('start-button');
    game.click('yes-button');
    assert.ok(game.visible('flavor-transition'));
    assert.ok(!game.visible('question-area'));
    assert.equal(game.text('flavor-text'), 'Oh, this is hard.');
    assert.ok(game.elements['yes-button'].disabled);
    assert.ok(game.elements['no-button'].disabled);
    game.flushTimers();
    assert.ok(!game.visible('flavor-transition'));
    assert.ok(game.visible('question-area'));
    assert.equal(game.text('question-text'), 'Second question?');
    game.click('back-button');
    game.click('no-button');
    game.flushTimers();
    assert.ok(game.visible('guess-screen'));
    assert.equal(game.text('guess-count'), 'Total guesses: 2 (1 question + final guess)');
});

for (const action of ['back-button', 'restart-button']) {
    test(`${action} cancels a pending flavor transition`, async () => {
        const game = await loadGame(flavoredTree());
        game.click('start-button');
        game.click('yes-button');
        game.click(action);
        game.flushTimers();
        assert.ok(!game.visible('flavor-transition'));
        assert.ok(game.visible('question-area'));
        assert.equal(game.text('question-text'), 'First question?');
        assert.equal(game.elements['back-button'].disabled, true);
        assert.equal(game.elements['yes-button'].disabled, false);
    });
}

test('V1 ignores generated V2 flavor metadata', async () => {
    const game = await loadGame(flavoredTree(), 'v1');
    game.click('start-button');
    game.click('yes-button');
    assert.ok(!game.visible('flavor-transition'));
    assert.equal(game.text('question-text'), 'Second question?');
});

test('reduced motion shows the beat without animating the arriving question', async () => {
    const game = await loadGame(flavoredTree(), 'v2', true);
    game.click('start-button');
    game.click('yes-button');
    assert.equal(game.text('flavor-text'), 'Oh, this is hard.');
    game.flushTimers();
    assert.equal(game.text('question-text'), 'Second question?');
    assert.ok(!game.elements['question-area'].classList.contains('question-arriving'));
});

test('changing versions cancels the pending transition', async () => {
    const game = await loadGame(flavoredTree());
    game.click('start-button');
    game.click('yes-button');
    game.elements['game-version'].value = 'v1';
    await game.elements['game-version'].change();
    game.flushTimers();
    assert.ok(game.visible('start-screen'));
    assert.ok(!game.visible('flavor-transition'));
    game.click('start-button');
    assert.equal(game.text('question-text'), 'First question?');
});
