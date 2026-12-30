import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as view from '../src/lib/services/activityView.ts';
import type { HistoryEntry } from '../src/lib/types/admin.ts';

const NOW = new Date('2026-12-30T15:15:00Z'); // Wednesday, 10:15 AM in the East
const ME = 'ryan@example.com';

const entry = (action: string, state: string, extra: Partial<HistoryEntry> = {}): HistoryEntry => ({
	id: 1,
	action,
	target: '2026-12-30-001',
	inputs: {},
	principal: ME,
	started_at: '2026-12-30T14:22:00Z',
	finished_at: state === 'running' ? null : '2026-12-30T14:37:00Z',
	state,
	reason: '',
	...extra
});
const said = (...args: Parameters<typeof entry>) => view.historyLine(entry(...args), ME, NOW);

test('a time says its day only when that is not today', () => {
	assert.equal(view.whenText('2026-12-30T14:22:00Z', NOW), '9:22 AM');
	assert.equal(view.whenText('2026-12-29T08:02:00Z', NOW), 'Tue 3:02 AM');
	// 11 PM on the 29th in the East is already the 30th in UTC.
	assert.equal(view.whenText('2026-12-30T04:00:00Z', NOW), 'Tue 11:00 PM');
	// The same weekday a week ago would read like today.
	assert.equal(view.whenText('2026-12-23T08:02:00Z', NOW), 'Dec 23, 3:02 AM');
	assert.equal(view.whenText('2025-12-29T08:02:00Z', NOW), 'Dec 29, 2025, 3:02 AM');
});

test('what was done is a sentence about who did it and to which day', () => {
	const done: [string, string][] = [
		['publish-rerun', 'You published the re-run of Dec 30'],
		['rerun-discard', 'You discarded the re-run of Dec 30'],
		['rerun-remove', 'You took the re-run of Dec 30 out of the queue'],
		['rerun-keep', 'You kept the re-run of Dec 30 after the live report changed'],
		['hero-undo', "You went back to the hero that the re-run of Dec 30 made"],
		['publish-hero', 'You published a hero for Dec 30'],
		['hero-discard', 'You discarded a hero draft for Dec 30'],
		['hero-keep', 'You kept a hero draft for Dec 30 after the live hero changed'],
		['hero-use', 'You put a hero draft into the re-run of Dec 30'],
		['promote', 'You published a preview for Dec 30'],
		['preview-create', 'You made a preview for Dec 30'],
		['preview-discard', 'You discarded a preview for Dec 30'],
		['preview-promote', 'You published a preview for Dec 30']
	];
	for (const [action, text] of done) {
		assert.deepEqual(said(action, 'succeeded'), { text, note: '', bad: false, when: '9:22 AM' });
	}
	for (const [action, text] of [
		['rebuild-web', 'You rebuilt the site'],
		['git-sync', 'You synced the site with main'],
		['admin-redeploy', 'You updated the panel']
	]) {
		assert.equal(said(action, 'succeeded', { target: null }).text, text);
	}
	assert.equal(
		said('git-sync', 'succeeded', { target: null, principal: 'chris@example.com' }).text,
		'chris@example.com synced the site with main'
	);
});

test('a hero draft says whether it was an edit or a new image', () => {
	assert.equal(said('hero-regen', 'succeeded', { inputs: { mode: 'edit' } }).text, 'You edited the hero of Dec 30');
	assert.equal(said('hero-regen', 'succeeded', { inputs: { mode: 'new' } }).text, 'You made a new hero for Dec 30');
	assert.equal(said('hero-regen', 'succeeded', { inputs: {} }).text, 'You made a hero draft for Dec 30');
});

test('a re-run was asked for, whatever became of it', () => {
	const line = (state: string, reason = '') => {
		const { text, note, bad } = said('rerun', state, { reason });
		assert.equal(text, 'You queued a re-run of Dec 30');
		return [note, bad];
	};
	assert.deepEqual(line('succeeded'), ['The new report was ready at 9:37 AM.', false]);
	assert.deepEqual(line('running'), ['Not finished yet.', false]);
	assert.deepEqual(line('removed'), ['Taken out of the queue at 9:37 AM.', false]);
	assert.deepEqual(line('cancelled', 'The run was cancelled on GitHub.'), ['The run was cancelled on GitHub.', false]);
	assert.deepEqual(line('failed', 'It stopped'), ['It failed at 9:37 AM. It stopped.', true]);
});

test('a failure never reads like something that was done', () => {
	assert.deepEqual(said('publish-rerun', 'failed', { reason: 'The commit was refused' }), {
		text: 'You tried to publish the re-run of Dec 30',
		note: 'It failed. The commit was refused.',
		bad: true,
		when: '9:22 AM'
	});
	// "refused" and "error" are how the time before jobs said it.
	for (const state of ['failed', 'refused', 'error']) {
		assert.equal(said('rebuild-web', state, { target: null }).text, 'You tried to rebuild the site');
		assert.equal(said('rebuild-web', state, { target: null }).bad, true);
	}
});

test('an end that is not known is not made up', () => {
	const line = (state: string, reason = '') => {
		const { text, note } = said('rebuild-web', state, { target: null, reason });
		return [text, note];
	};
	assert.deepEqual(line('running'), ['You started to rebuild the site', 'Not finished yet.']);
	assert.deepEqual(line('started'), ['You started to rebuild the site', 'How it ended was not recorded.']);
	assert.deepEqual(line('unknown', 'The host kept no record'), [
		'You started to rebuild the site',
		'The host kept no record.'
	]);
	assert.deepEqual(said('publish-hero', 'replaced', { reason: 'A newer hero replaced it' }).note, 'A newer hero replaced it.');
});

test('a run on GitHub that was asked for before there were re-runs', () => {
	assert.deepEqual(
		[said('pipeline-dispatch', 'started', { target: '2026-08-03' }).text, said('pipeline-dispatch', 'error', { target: null }).text],
		['You started a run for Aug 3 on GitHub', 'You tried to start a run on GitHub']
	);
});

test('an action without words of its own is still listed', () => {
	assert.equal(said('something-new', 'succeeded').text, 'You did “something new” for Dec 30');
});

test('who started a run', () => {
	assert.deepEqual(
		(['schedule', 'watchdog', 'panel', null] as const).map(view.startedBy),
		['Schedule', 'Watchdog', 'You', 'On GitHub']
	);
});

test('what is hidden is counted', () => {
	assert.equal(view.hiddenText(0), '');
	assert.equal(view.hiddenText(1), '1 schedule check that ends by design is hidden.');
	assert.equal(view.hiddenText(6), '6 schedule checks that end by design are hidden.');
});

test('the total only counts what is known', () => {
	const cost = (...costs: (number | null)[]) => view.costTotal(costs.map((cost_usd) => ({ cost_usd })));
	assert.equal(cost(1.25, 1.78), 'These 2 runs cost $3.03.');
	assert.equal(cost(1.25, null, 1), 'The costs that are known add up to $2.25.');
	assert.equal(cost(1.25), 'This run cost $1.25.');
	assert.equal(cost(null), '');
	assert.equal(cost(), '');
});

test('nothing is running only when everything answered', () => {
	const idle = { queue: [], jobs: [], run: { state: 'idle' as const, error: null } };
	assert.equal(view.idleText(idle), 'Nothing is running. The next scheduled run starts at 3:00 AM.');
	assert.equal(view.idleText({ ...idle, run: null }), 'Whether the daily run is running is not known.');
	assert.equal(view.idleText({ ...idle, run: { state: 'unknown', error: 'x' } }), 'Whether the daily run is running is not known.');
	assert.equal(view.idleText({ ...idle, queue: null }), 'What is running could not be read.');
	assert.equal(view.idleText({ ...idle, queue: undefined }), '');
	assert.equal(view.idleText({ ...idle, jobs: null }), 'What is running could not be read.');
	assert.equal(view.idleText({ ...idle, run: { state: 'running', error: null } }), '');
	assert.equal(view.idleText({ ...idle, jobs: [{}] }), '');
	assert.equal(view.idleText({ ...idle, queue: [{}] }), '');
});

test('a step says how it went', () => {
	const step = (status: string, conclusion: string | null, duration_seconds: number | null = 5) =>
		view.stepText({ name: 'x', status, conclusion, duration_seconds });
	assert.deepEqual(step('completed', 'success', 754), { icon: 'ok', tone: 'ok', word: 'Done', time: '12:34' });
	assert.deepEqual(step('completed', 'failure'), { icon: 'failed', tone: 'bad', word: 'Failed', time: '0:05' });
	assert.equal(step('completed', 'timed_out').word, 'Failed');
	assert.deepEqual(step('completed', 'skipped', 0), { icon: 'clock', tone: 'none', word: 'Skipped', time: '' });
	assert.equal(step('completed', 'cancelled').word, 'Cancelled');
	assert.deepEqual(step('in_progress', null, null), { icon: 'spinner', tone: 'none', word: 'Running', time: '' });
	assert.equal(step('queued', null, null).word, 'Waiting');
});
