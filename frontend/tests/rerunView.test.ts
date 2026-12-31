import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as view from '../src/lib/services/rerunView.ts';
import type { DayRun, Rerun, Review } from '../src/lib/types/admin.ts';

const NOW = new Date('2026-12-30T14:12:00Z'); // 9:12 AM in the East

const rerun = (state: Rerun['state'], extra: Partial<Rerun> = {}): Rerun => ({
	id: 7,
	name: '2026-12-29-001',
	date: '2026-12-29',
	state,
	reason: null,
	asked_at: '2026-12-30T14:04:00Z',
	by: 'ryan@example.com',
	run_id: 1,
	html_url: 'https://gh/1',
	on_github: 'in_progress',
	phase: 'working',
	began: '2026-12-30T14:04:20Z',
	ended: null,
	seconds: null,
	cost_usd: null,
	...extra
});
const waiting = (extra: Partial<Rerun> = {}) =>
	rerun('waiting', { id: 8, date: '2026-12-30', began: null, on_github: null, phase: null, reason: 'Waits for Dec 29.', ...extra });

test('the strip says what runs, for how long, and what is next', () => {
	const [entry, ...rest] = view.strip([rerun('running'), waiting()], NOW);
	assert.equal(entry.title, 'Re-running Dec 29.');
	assert.equal(entry.text, 'Collecting and analyzing, 8 minutes so far. Next: Dec 30.');
	assert.deepEqual([entry.href, entry.link], ['/admin/days?date=2026-12-29', 'See the queue']);
	assert.deepEqual(rest, []);
});

test('a queue that waits says for what', () => {
	const [entry] = view.strip([waiting({ reason: "Waits for today's 3:00 AM run." })], NOW);
	assert.equal(entry.title, 'The re-run of Dec 30 is waiting.');
	assert.equal(entry.text, "Waits for today's 3:00 AM run.");
	assert.equal(entry.icon, 'clock');
});

test('a review and a failure stay on the strip beside what runs', () => {
	const entries = view.strip([rerun('failed', { id: 1 }), rerun('ready', { id: 2 }), rerun('running', { id: 3 })], NOW);
	assert.deepEqual(entries.map((e) => [e.icon, e.title, e.href]), [
		['failed', 'The re-run of Dec 29 failed.', '/admin/days?date=2026-12-29'],
		['eye', 'Dec 29 is ready for your review.', '/admin/review?id=2'],
		['spinner', 'Re-running Dec 29.', '/admin/days?date=2026-12-29']
	]);
});

test('a problem while it runs is said, and unknown progress is not invented', () => {
	assert.match(view.strip([rerun('running', { reason: 'GitHub could not be read' })], NOW)[0].text, /GitHub could not be read\.$/);
	assert.equal(view.phaseText(rerun('running', { on_github: 'queued' })), 'Waiting for GitHub to start it');
	assert.equal(view.phaseText(rerun('running', { phase: null })), 'Preparing');
	assert.equal(view.phaseText(rerun('fetching')), 'Fetching the new report');
});

test('a date is offered once', () => {
	assert.ok(view.openRerun([rerun('ready')], '2026-12-29'));
	assert.ok(!view.openRerun([rerun('failed')], '2026-12-29'));
	assert.ok(!view.openRerun([rerun('ready')], '2026-12-30'));
	assert.ok(!view.openRerun(null, '2026-12-30'));
});

test('only what was not started can be taken out', () => {
	assert.ok(view.removable(waiting()));
	assert.ok(view.removable(rerun('starting', { reason: 'GitHub refused it' })));
	assert.ok(!view.removable(rerun('starting')));
	assert.ok(!view.removable(rerun('running')));
});

test('the dialog says what the last runs cost', () => {
	const costs = { runs: 7, newest: true, low: 0.812, high: 1.54 };
	assert.equal(view.costLine(costs), 'The last 7 runs cost $0.81 to $1.54.');
	assert.equal(view.costLine({ ...costs, newest: false }), 'Recent runs cost $0.81 to $1.54.');
	assert.equal(view.costLine({ runs: 1, newest: true, low: 1, high: 1 }), 'The last run cost $1.00.');
	assert.equal(view.costLine(null), 'What recent runs cost is not known.');
});

test('the dialog says what Reddit uses, or that it is not known', () => {
	assert.equal(view.redditLine({ daily: '170 credits', left: '426 credits' }), 'Reddit uses about 170 of your 426 credits.');
	assert.match(view.redditLine({ daily: '170 credits', left: null }), /is not known/);
	assert.match(view.redditLine({ daily: null, left: null }), /is not known/);
});

test('the dialog says that Reddit may be thin, only for a date more than two days old', () => {
	for (const date of ['2026-12-30', '2026-12-29', '2026-12-28']) {
		assert.equal(view.thinRedditLine(date, NOW), null);
	}
	assert.equal(
		view.thinRedditLine('2026-12-27', NOW),
		'This date is more than two days old, so Reddit may come back with fewer posts than usual.'
	);
	// 11 PM in the East, when it is already the next day in UTC.
	assert.equal(view.thinRedditLine('2026-12-27', new Date('2026-12-30T04:00:00Z')), null);
});

test('the dialog says what is ahead', () => {
	const offer = { date: '2026-12-30', ahead: [], hold: null, error: null, live: true, costs: null, reddit: { daily: null, left: null } };
	assert.equal(view.waitLine(offer), null);
	assert.equal(view.waitLine({ ...offer, ahead: ['Dec 28', 'Dec 29'] }), 'It starts after Dec 28 and Dec 29.');
	assert.equal(view.waitLine({ ...offer, hold: 'Waits for the daily run.' }), 'Waits for the daily run.');
	assert.match(view.waitLine({ ...offer, error: '502' }) ?? '', /GitHub/);
});

test('the steps show where it is', () => {
	const states = (r: Rerun) => view.rerunSteps(r, [720, 1200], NOW).map((s) => s.state).join(' ');
	assert.equal(states(waiting()), 'now next next next next');
	assert.equal(states(rerun('starting', { phase: null })), 'done now next next next');
	assert.equal(states(rerun('running')), 'done done now next next');
	assert.equal(states(rerun('fetching')), 'done done now next next');
	assert.equal(states(rerun('ready')), 'done done done now next');
	const steps = view.rerunSteps(rerun('running'), [720, 1200], NOW);
	assert.equal(steps[0].note, '9:04 AM');
	assert.equal(steps[2].note, '8 min so far. Runs take 12 to 20.');
	assert.equal(view.rerunSteps(rerun('running'), null, NOW)[2].note, '8 min so far.');
});

test('publishing is live only when the public site says so', () => {
	const at = (state: Rerun['state']) => view.publishRerunSteps(rerun(state)).map((s) => s.state).join(' ');
	assert.equal(at('saving'), 'now next next');
	assert.equal(at('deploying'), 'done now next');
	assert.equal(at('live'), 'done done done');
});

const run = (result: DayRun['result'], extra: Partial<DayRun> = {}): DayRun => ({
	id: 1, began: '2026-12-30T08:02:00Z', by: 'schedule', result, missing: null,
	seconds: 960, cost_usd: 1.05, html_url: '', ...extra
});

test('a run says what it published', () => {
	const text = (r: DayRun) => view.runResult(r).text;
	assert.equal(text(run('published', { missing: { without: ['Twitter'], little: [] } })), 'Published without Twitter');
	assert.equal(text(run('published', { missing: { without: [], little: ['Twitter'] } })), 'Published with little from Twitter');
	assert.equal(text(run('published', { missing: { without: [], little: [] } })), 'Published');
	const unknown = view.runResult(run('published'));
	assert.deepEqual([unknown.text, unknown.tone], ['Published. Its sources are not known', 'none']);
	assert.equal(view.runResult(run('unpublished')).tone, 'none');
	assert.equal(view.runBy(run('failed', { by: null })), 'On GitHub, by hand');
	assert.equal(view.runBy(run('running', { by: 'panel' })), 'You, from the panel');
});

test('the review names the time, the length and the cost', () => {
	const done = rerun('ready', { ended: '2026-12-30T14:37:00Z', seconds: 900, cost_usd: 1.246 });
	assert.equal(view.finishedText(done), 'Finished 9:37 AM, took 15 minutes, cost $1.25.');
	assert.equal(view.finishedText({ ...done, cost_usd: null }), 'Finished 9:37 AM, took 15 minutes, cost unknown.');
});

test('a change is coloured only where something was or is wrong', () => {
	type Source = NonNullable<Review['report']>['sources'][number];
	const side = (count: number | null, status = 'ok') => ({ count, status, reasons: [] }) as unknown as Source['new'];
	const by = (live: Source['live'], now: Source['new']) => view.change({ name: 'x', label: 'X', live, new: now });
	assert.deepEqual(by(side(48), side(58)), { text: '+10', tone: 'none' });
	assert.deepEqual(by(side(0, 'failed'), side(1623)), { text: '+1,623', tone: 'ok' });
	assert.deepEqual(by(side(623), side(0, 'failed')), { text: '-623', tone: 'bad' });
	assert.deepEqual(by(side(733), side(733)), { text: '0', tone: 'none' });
	assert.deepEqual(by(null, side(3)), { text: '', tone: 'none' });
});
