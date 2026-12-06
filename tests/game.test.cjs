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
async function loadGame(data = tree) {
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
    elements['game-version'].value = html.match(/<option value="([^"]+)" selected>/)[1];
    vm.runInNewContext(script, {
        document: {
            getElementById: id => { assert.ok(elements[id], `Missing element: ${id}`); return elements[id]; },
            createElement: () => element(),
            addEventListener: (name, callback) => callback(),
        },
        fetch: async url => ({ ok: true, json: async () => url === 'decision-tree.json' ? data : [] }),
        console: { log() {}, error: console.error },
    });
    await new Promise(resolve => setImmediate(resolve));
    return {
        elements,
        click: id => elements[id].click(),
        visible: id => !elements[id].classList.contains('hidden'),
        text: id => elements[id].textContent,
    };
}

test('V2 defaults, counts the current route, and goes back from a final guess', async () => {
    const game = await loadGame();
    assert.equal(game.elements['game-version'].value, 'v2');
    game.click('start-button');
    assert.equal(game.elements['back-button'].disabled, true);
    game.click('yes-button');
    game.click('yes-button');
    assert.ok(game.visible('guess-screen'));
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
    const game = await loadGame();
    game.elements['game-version'].value = 'v1';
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
