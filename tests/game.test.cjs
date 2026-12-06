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
async function loadGame(data = tree, version = 'v2', cards = [], autoPreference = true) {
    const requestedAssets = [];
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
            return { ok: true, json: async () => url.startsWith('decision-tree') ? data : cards };
        },
        console: { log() {}, error: console.error },
    });
    await new Promise(resolve => setImmediate(resolve));
    return {
        elements,
        requestedAssets,
        click: id => {
            elements[id].click();
            // Existing routing tests play with all cards. Preference flow has
            // dedicated tests below, which disable this convenience.
            if (autoPreference && !elements['preference-screen'].classList.contains('hidden')) {
                elements['preference-no-button'].click();
            }
        },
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

const pricedCards = [
    { name: 'Alpha', price_usd: 0.99 },
    { name: 'Beta', price_usd: 1 },
    { name: 'Gamma', price_usd: 12.5 },
    { name: 'Delta', price_usd: null },
];

test('V2 asks an uncounted preference before any card question', async () => {
    const game = await loadGame(tree, 'v2', pricedCards, false);
    game.click('start-button');
    assert.ok(game.visible('preference-screen'));
    assert.ok(!game.visible('game-screen'));
    assert.ok(!game.visible('pool-count'));
    assert.ok(!game.visible('game-intro'));
    game.click('preference-no-button');
    assert.equal(game.text('question-text'), 'First question?');
    assert.equal(game.text('pool-count'), '4 cards remaining');
    assert.equal(game.elements['back-button'].disabled, true);
    game.click('yes-button');
    game.click('yes-button');
    assert.equal(game.text('guess-count'), 'Total guesses: 3 (2 questions + final guess)');
});

test('skipping cheap cards keeps $1 and unknown prices, pruning empty branches', async () => {
    const game = await loadGame(tree, 'v2', pricedCards, false);
    game.click('start-button');
    game.click('preference-yes-button');
    assert.equal(game.text('pool-count'), '3 cards remaining');
    game.click('yes-button');
    assert.ok(game.visible('guess-screen'));
    assert.equal(game.text('guess-text'), 'Beta');
    assert.equal(game.text('pool-count'), '1 card remaining');
    assert.equal(game.text('guess-count'), 'Total guesses: 2 (1 question + final guess)');
    game.click('guess-back-button');
    assert.equal(game.text('pool-count'), '3 cards remaining');
    assert.equal(game.text('question-text'), 'First question?');
    game.click('no-button');
    assert.equal(game.text('pool-count'), '2 cards remaining');
    assert.deepEqual(game.elements['possible-guesses-container'].children.map(button => button.textContent), ['Gamma', 'Delta']);
});

test('a new V2 round asks again and restores the original tree when choosing No', async () => {
    const game = await loadGame(tree, 'v2', pricedCards, false);
    game.click('start-button');
    game.click('preference-yes-button');
    game.click('restart-button');
    assert.ok(game.visible('preference-screen'));
    game.click('preference-no-button');
    assert.equal(game.text('pool-count'), '4 cards remaining');
    game.click('yes-button');
    assert.equal(game.text('question-text'), 'Second question?');
    game.click('yes-button');
    assert.equal(game.text('guess-text'), 'Alpha');
    game.click('correct-button');
    game.click('play-again-button');
    assert.ok(game.visible('preference-screen'));
});

test('an empty filtered pool keeps the preference open and offers all cards', async () => {
    const game = await loadGame({ card_name: 'Alpha' }, 'v2', pricedCards, false);
    game.click('start-button');
    game.click('preference-yes-button');
    assert.ok(game.visible('preference-screen'));
    assert.ok(game.visible('modal'));
    game.click('modal-close-button');
    game.click('preference-no-button');
    assert.equal(game.text('guess-text'), 'Alpha');
    assert.equal(game.text('guess-count'), 'Total guesses: 1 (0 questions + final guess)');
});

test('V1 never asks or applies the price preference', async () => {
    const game = await loadGame(tree, 'v1', pricedCards, false);
    game.click('start-button');
    assert.ok(!game.visible('preference-screen'));
    assert.ok(game.visible('game-screen'));
    game.click('yes-button');
    game.click('yes-button');
    assert.equal(game.text('guess-text'), 'Alpha');
});
