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
async function loadGame(data = tree, version = 'v2', reducedMotion = false, mobileWidth = null) {
    const requestedAssets = [];
    const animations = [];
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
            children: [], style: {}, attributes: {}, disabled: false, open: false,
            setAttribute(name, value) { this.attributes[name] = value; },
            showModal() { this.open = true; },
            close() { this.open = false; },
            get textContent() { return this.children.map(child => child.textContent).join(''); },
            set textContent(value) { this.children = value ? [{ textContent: value }] : []; },
            set innerHTML(value) { this.children = []; },
            appendChild(child) { this.children.push(child); child.parent = this; },
            remove() { if (this.parent) this.parent.children = this.parent.children.filter(child => child !== this); },
            getBoundingClientRect() { return { left: 20, top: 80, bottom: 360, width: 900, height: 700 }; },
            addEventListener(name, callback) { listeners[name] = callback; },
            animate(frames, options) {
                const animation = { element: this, frames, options, cancelled: false,
                    cancel() { this.cancelled = true; } };
                animations.push(animation);
                return animation;
            },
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
    if (mobileWidth) elements['card-pool-field'].getBoundingClientRect = () => ({
        left: 16, top: 460, bottom: 600, width: mobileWidth - 32, height: 140,
    });
    vm.runInNewContext(script, {
        document: {
            body: element(),
            getElementById: id => { assert.ok(elements[id], `Missing element: ${id}`); return elements[id]; },
            createElement: tagName => Object.assign(element(), { tagName }),
            createTextNode: textContent => ({ textContent }),
            addEventListener: (name, callback) => callback(),
        },
        fetch: async url => {
            requestedAssets.push(url);
            return { ok: true, json: async () => url.startsWith('decision-tree') ? data : [] };
        },
        console: { log() {}, error: console.error },
        window: { matchMedia: query => ({ matches: query === '(prefers-reduced-motion: reduce)'
            ? reducedMotion : mobileWidth !== null && mobileWidth <= 620 }) },
        setTimeout: callback => { timers.set(++timerId, callback); return timerId; },
        clearTimeout: id => timers.delete(id),
    });
    await new Promise(resolve => setImmediate(resolve));
    return {
        elements,
        animations,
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
        accessibleText: id => elements[id].children.map(child => child.alt || child.textContent).join(''),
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
    assert.equal(game.text('question-text'), 'Does it have an activated ability?');
    assert.equal(game.text('question-subtitle'), "Basic lands have an activated ability, even though it's rarely printed on the card. If a card has a colon on it, then it has an activated ability.");
    game.click('yes-button');
    assert.ok(!game.visible('question-subtitle'));
    assert.ok(game.visible('color-identity-help'));
    game.click('color-identity-help');
    assert.ok(game.elements['color-identity-dialog'].open);
    game.click('color-identity-close');
    assert.ok(!game.elements['color-identity-dialog'].open);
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
        assert.equal(game.text('question-subtitle'), question.includes('keywords:')
            ? 'For dual faced cards, use the keywords from both sides.'
            : 'For dual faced cards, use the types from both sides.');
    }
});

test('starts-with tiebreakers explain explicit prefixes and capitalization', async () => {
    const game = await loadGame({
        question: 'Does its name start with “B” or “C”?', phase: 'name',
        fallback_group_size: 2, name_test: {kind: 'starts_with', prefixes: ['b', 'c']},
        yes: {card_name: 'Beta'}, no: {card_name: 'Delta'},
    });
    game.click('start-button');
    assert.match(game.text('question-subtitle'), /Ignore capitalization/);
    assert.match(game.text('question-subtitle'), /any one/);
    assert.ok(game.visible('name-phase-notice'));
});

test('combined name tiebreakers explain and and inclusive or', async () => {
    for (const mode of ['and', 'or']) {
        const game = await loadGame({
            question: `Does its name contain exactly 2 words ${mode} contain an apostrophe?`,
            phase: 'name', fallback_group_size: 2,
            yes: {card_name: 'Alpha'}, no: {card_name: 'Beta'},
        });
        game.click('start-button');
        assert.match(game.text('question-subtitle'), /both must be true/);
        assert.match(game.text('question-subtitle'), /at least one.*including when both/);
    }
});

test('all color identity questions get V2 popup help', async () => {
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
        assert.ok(!game.visible('question-subtitle'));
        assert.ok(game.visible('color-identity-help'));
        game.click('color-identity-help');
        assert.ok(game.elements['color-identity-dialog'].open);
        game.click('yes-button');
        assert.ok(!game.elements['color-identity-dialog'].open);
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
        ['Does it have an activated ability that costs mana?', /zero mana and tap this permanent alone don't count/],
        ['Does an activated ability have {T} in its cost?', /tap symbol after the colon/],
        ['Does an activated ability cost life?', /Life lost when the ability resolves doesn't count/],
        ['Do you discard a card to activate an ability?', /Discarding as part of the effect doesn't count/],
        ['Do you sacrifice something to activate an ability?', /Sacrificing as part of the effect doesn't count/],
        ...[1, 2, 3, 4, 5, 6].map(n => [`Does it say to add exactly ${n} mana?`, /Count the mana produced, not the cost to use the ability/]),
        ['Does it say to add at least 3 mana?', /Count the mana produced, not the cost to use the ability/],
        ['Does an activated ability cost no mana?', /Does the ability cost.*or require no mana payment at all/],
        ...[1, 2, 3, 4, 5, 6].map(n => [`Does an activated ability cost exactly ${n} mana?`, /Don't count the casting cost/]),
        ...[1, 2, 3].map(n => [`Does its rules text show exactly ${n} activated ${n === 1 ? 'ability' : 'abilities'}?`, /colon form is shown/]),
        ['Does its rules text show at least 4 activated abilities?', /colon form is shown/],
    ];
    assert.equal(new Set(cases.map(([q]) => q)).size, 34);
    for (const [question, expected] of cases) {
        const data = { question, yes: { card_name: 'Alpha' }, no: { card_name: 'Beta' } };
        const v2 = await loadGame(data);
        v2.click('start-button');
        assert.match(v2.accessibleText('question-subtitle'), expected);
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
        assert.match(game.text('question-subtitle'), /every face/);
    }
});

test('V2 explains value groups, parity, hybrid colors and separate faces', async () => {
    for (const [question,pattern] of [
        ['Is its mana value 1, 3, or 5?',/^Lands with no cost have a mana value of zero\.$/],
        ['Is its mana value odd?',/^Zero is an even number\.$/],
        ['Is its mana value even?',/^Zero is an even number\.$/],
        ['Does its mana cost include blue and green?',/both blue and green in the same face's casting cost/],
        ['Does its mana cost include blue or green?',/blue or green.*only one is needed/],
        ['Does its mana cost include blue?',/Look for blue mana.*hybrid symbol containing blue counts/],
        ['Does its mana cost include white, blue, or black?',/white, blue, or black.*only one is needed/],
        ['Does its mana cost contain blue and green, with no other colors?',/include blue and green, with no other colors/],
        ['Does its mana cost contain blue, with no other colors?',/include blue, with no other colors/],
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
    assert.equal(game.animations.length, 0);
});

test('larger game and guess animations stay interruptible through restart and replay', async () => {
    const game = await loadGame();
    const latest = id => game.animations.filter(animation => animation.element === game.elements[id]).at(-1);
    game.click('start-button');
    const opening = latest('game-screen');
    game.click('yes-button');
    assert.ok(opening.cancelled);
    const question = latest('question-area');
    assert.ok(opening.options.duration > question.options.duration);
    game.click('restart-button');
    assert.ok(question.cancelled);
    assert.equal(game.text('question-text'), 'First question?');
    const restart = latest('game-screen');
    assert.ok(restart.options.duration > question.options.duration);
    assert.notDeepEqual(restart.frames, opening.frames);
    game.click('yes-button');
    game.click('yes-button');
    const reveal = latest('guess-screen');
    const fieldCards = game.elements['card-pool-field'].children;
    const card = game.animations.filter(animation => fieldCards.includes(animation.element)).at(-1);
    assert.ok(reveal.options.duration > question.options.duration);
    game.click('guess-back-button');
    assert.ok(reveal.cancelled);
    assert.ok(card.cancelled);
    game.click('yes-button');
    game.click('correct-button');
    assert.ok(latest('result-screen'));
    game.click('play-again-button');
    assert.deepEqual(latest('game-screen').frames, opening.frames);
    assert.equal(game.text('question-text'), 'First question?');
});

test('reduced motion skips animations across start, questions, restart, guess and replay', async () => {
    const game = await loadGame(tree, 'v2', true);
    for (const id of ['start-button', 'yes-button', 'restart-button', 'yes-button',
        'yes-button', 'correct-button', 'play-again-button']) game.click(id);
    assert.equal(game.animations.length, 0);
    assert.equal(game.text('question-text'), 'First question?');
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

test('questions and guidance render actual local symbols with accessible names in both versions', async () => {
    const question = 'Does an activated ability have {T} in its cost?';
    for (const version of ['v1', 'v2']) {
        const game = await loadGame({ question, yes: tree, no: tree }, version);
        game.click('start-button');
        const images = game.elements['question-text'].children.filter(child => child.tagName === 'img');
        assert.equal(images.length, 1);
        assert.equal(images[0].src, 'assets/mana/T.svg');
        assert.equal(images[0].alt, 'tap this permanent');
        assert.doesNotMatch(game.text('question-text'), /[{}]/);
        if (version === 'v2') {
            assert.equal(game.elements['question-subtitle'].children.find(child => child.tagName === 'img').src, 'assets/mana/T.svg');
        }
        game.click('yes-button');
        assert.equal(game.text('question-text'), 'First question?');
        game.click('back-button');
        assert.equal(game.elements['question-text'].children.filter(child => child.tagName === 'img').length, 1);
    }
});

test('symbol rendering handles adjacent, hybrid and Phyrexian symbols and keeps other text literal', async () => {
    const question = 'Pay {2}{G}{W/U}{B/P}{C}{S}{X}{Q}{½}{∞}. <b>Text</b> {unknown}';
    const game = await loadGame({ question, yes: tree, no: tree });
    game.click('start-button');
    const children = game.elements['question-text'].children;
    const images = children.filter(child => child.tagName === 'img');
    assert.deepEqual(images.map(image => image.src), ['2', 'G', 'WU', 'BP', 'C', 'S', 'X', 'Q', 'HALF', 'INFINITY'].map(name => `assets/mana/${name}.svg`));
    assert.ok(images.every(image => image.alt && image.title === image.alt));
    assert.equal(game.text('question-text'), 'Pay . <b>Text</b> {unknown}');
    assert.ok(children.every(child => !child.tagName || child.tagName === 'img'));
});

test('every supported symbol has a bundled SVG', () => {
    const manifest = script.match(/const cardSymbols = (\{[\s\S]*?\n            \});/)[1];
    const symbols = vm.runInNewContext(`(${manifest})`);
    assert.ok(Object.keys(symbols).length >= 80);
    for (const [filename, label] of Object.values(symbols)) {
        const svg = readFileSync(require('node:path').join(__dirname, '../assets/mana', filename), 'utf8');
        assert.match(svg, /<svg[ >]/);
        assert.ok(label);
    }
});


test('all mana examples in explanations render as symbols', async () => {
    for (const [question, filenames] of [
        ['Can it add colorless mana?', ['C']],
        ['Does it say to add exactly 2 mana?', ['R', 'G', 'G', 'U']],
        ['Does it have an activated ability that costs mana?', ['0', 'T']],
        ['Does an activated ability cost exactly 3 mana?', ['2', 'G', '2W']],
    ]) {
        const game = await loadGame({ question, yes: tree, no: tree });
        game.click('start-button');
        assert.doesNotMatch(game.text('question-subtitle'), /[{}]/);
        assert.deepEqual(game.elements['question-subtitle'].children.filter(child => child.tagName === 'img').map(image => image.src), filenames.map(name => `assets/mana/${name}.svg`));
    }
});


test('color identity popup stays scoped to V2 identity questions', async () => {
    for (const [question, version] of [
        ['Does its color identity include white?', 'v1'],
        ["Does it add mana based on your commander's color identity?", 'v2'],
        ['Is its mana value odd?', 'v2'],
    ]) {
        const game = await loadGame({ question, yes: tree, no: tree }, version);
        game.click('start-button');
        assert.ok(!game.visible('color-identity-help'));
        assert.ok(!game.elements['color-identity-dialog'].open);
    }
});

test('pool field fades an exact subset, keeps survivors, and grows them into the gaps', async () => {
    const game = await loadGame();
    game.click('start-button');
    const field = game.elements['card-pool-field'];
    const original = [...field.children];
    assert.equal(original.length, 4);
    game.flushTimers();
    const originalWidth = parseFloat(original[0].style.width);
    game.click('yes-button');
    const eliminated = original.filter(card => card.style.opacity === '0');
    assert.equal(eliminated.length, 2);
    for (const card of eliminated) {
        assert.ok(game.animations.some(animation => animation.element === card
            && animation.frames.at(-1).opacity === 0));
    }
    game.flushTimers();
    assert.equal(field.children.length, 2);
    assert.ok(field.children.every(card => original.includes(card) && !eliminated.includes(card)));
    assert.ok(parseFloat(field.children[0].style.width) > originalWidth);
    game.click('back-button');
    game.flushTimers();
    assert.equal(field.children.length, 4);
});

test('large pools stay bounded and converge to exact card counts before the final guess', async () => {
    const names = count => Array.from({ length: count }, (_, i) => `Card ${i}`);
    const game = await loadGame({ question: 'Narrow pool?',
        yes: { remainingPossibleCardNames: names(96) },
        no: { remainingPossibleCardNames: names(39904) },
    });
    game.click('start-button');
    const field = game.elements['card-pool-field'];
    assert.ok(field.children.length > 96 && field.children.length <= 480);
    assert.ok(!html.includes('id="pool-scale"'));
    assert.ok(!html.includes('shapes represent'));
    game.click('yes-button');
    game.flushTimers();
    assert.equal(field.children.length, 96);
    game.click('guess-back-button');
    game.flushTimers();
    assert.ok(field.children.length > 96 && field.children.length <= 480);
});

test('mobile pools fit below the panel and converge to an exact small pool through backtracking', async () => {
    for (const width of [320, 390, 620]) {
        const names = count => Array.from({ length: count }, (_, i) => `Card ${i}`);
        const game = await loadGame({ question: 'Narrow pool?',
            yes: { remainingPossibleCardNames: names(24) },
            no: { remainingPossibleCardNames: names(39976) },
        }, 'v2', false, width);
        game.click('start-button');
        const field = game.elements['card-pool-field'];
        assert.ok(field.children.length <= 48);
        const checkBounds = () => {
            for (const card of field.children) {
                const { left, top, width: cardWidth, height } = card.style;
                assert.ok(parseFloat(cardWidth) >= 16, 'Card outlines should remain readable');
                assert.ok(parseFloat(left) >= 0 && parseFloat(top) >= 0);
                assert.ok(parseFloat(left) + parseFloat(cardWidth) <= width - 32 + .01);
                assert.ok(parseFloat(top) + parseFloat(height) <= 140.01);
            }
        };
        checkBounds();
        game.click('yes-button');
        game.flushTimers();
        assert.equal(field.children.length, 24);
        checkBounds();
        game.click('guess-back-button');
        game.flushTimers();
        assert.ok(field.children.length > 24 && field.children.length <= 48);
        checkBounds();
    }
});

test('mobile reveals the final image immediately and restores the pool when going back', async () => {
    const game = await loadGame(tree, 'v2', false, 390);
    game.click('start-button');
    game.click('yes-button');
    game.click('yes-button');
    assert.ok(!game.visible('card-pool-field'));
    assert.notEqual(game.elements['card-image'].style.visibility, 'hidden');
    assert.ok(game.animations.some(animation => animation.element === game.elements['card-image']));
    game.click('guess-back-button');
    game.flushTimers();
    assert.ok(game.visible('card-pool-field'));
    assert.equal(game.elements['card-pool-field'].children.length, 2);
});

test('the final survivor flips to the card image, and back cancels a pending flip', async () => {
    const game = await loadGame();
    game.click('start-button');
    game.click('yes-button');
    game.click('yes-button');
    const image = game.elements['card-image'];
    assert.equal(image.style.visibility, 'hidden');
    game.click('guess-back-button');
    game.flushTimers();
    assert.equal(image.style.visibility, '');
    assert.ok(game.visible('card-pool-field'));
    assert.equal(game.elements['card-pool-field'].children.length, 2);
    game.click('yes-button');
    game.flushTimers();
    assert.equal(image.style.visibility, '');
    assert.ok(!game.visible('card-pool-field'));
    const flip = game.animations.find(animation => animation.frames.at(-1).transform === 'rotateY(180deg)');
    assert.ok(flip);
    assert.equal(flip.element.children[1].src, image.src);
    game.click('correct-button');
    game.click('play-again-button');
    game.flushTimers();
    assert.equal(game.elements['card-pool-field'].children.length, 4);
    assert.ok(game.visible('card-pool-field'));
});

test('reduced motion removes the card field and reveals without a flip', async () => {
    const game = await loadGame(tree, 'v2', true);
    game.click('start-button');
    game.click('yes-button');
    assert.equal(game.elements['card-pool-field'].children.length, 0);
    assert.ok(!game.visible('card-pool-field'));
    game.click('yes-button');
    assert.equal(game.elements['card-pool-field'].children.length, 0);
    assert.ok(!game.visible('card-pool-field'));
    assert.notEqual(game.elements['card-image'].style.visibility, 'hidden');
    assert.equal(game.animations.length, 0);
});


test('saved question explanations appear in V2 and remain hidden in V1', async () => {
    const data = {
        question: 'Does its name repeat a starting letter or sound across words?',
        explanation: 'Repeated initial letters or sounds count; ignore capitalization.',
        yes: { card_name: 'Alpha' }, no: { card_name: 'Beta' },
    };
    const v2 = await loadGame(data, 'v2');
    v2.click('start-button');
    assert.equal(v2.text('question-subtitle'), data.explanation);
    assert.ok(v2.visible('question-subtitle'));
    const v1 = await loadGame(data, 'v1');
    v1.click('start-button');
    assert.equal(v1.text('question-subtitle'), '');
    assert.ok(!v1.visible('question-subtitle'));
});


test('motion toggle cancels active animations and skips all future motion until reenabled', async () => {
    const game = await loadGame();
    game.click('start-button');
    game.click('yes-button');
    const pending = game.animations.filter(animation => !animation.cancelled);
    game.click('motion-toggle');
    assert.equal(game.text('motion-toggle-label'), 'Motion off');
    assert.ok(!game.visible('card-pool-field'));
    assert.equal(game.elements['card-pool-field'].children.length, 0);
    assert.equal(game.elements['motion-toggle'].attributes['aria-pressed'], 'true');
    assert.ok(pending.every(animation => animation.cancelled));
    const count = game.animations.length;
    game.click('yes-button');
    game.flushTimers();
    assert.equal(game.animations.length, count);
    assert.notEqual(game.elements['card-image'].style.visibility, 'hidden');
    game.click('guess-back-button');
    game.click('motion-toggle');
    assert.equal(game.text('motion-toggle-label'), 'Motion on');
    assert.ok(game.visible('card-pool-field'));
    assert.equal(game.elements['card-pool-field'].children.length, 2);
    game.click('yes-button');
    assert.ok(game.animations.length > count);
});

test('motion toggle follows system Reduce Motion and cannot override it', async () => {
    const game = await loadGame(tree, 'v2', true);
    assert.equal(game.text('motion-toggle-label'), 'Motion off');
    assert.equal(game.elements['motion-toggle'].disabled, true);
    assert.match(game.elements['motion-toggle'].attributes['aria-label'], /system Reduce Motion/);
});
