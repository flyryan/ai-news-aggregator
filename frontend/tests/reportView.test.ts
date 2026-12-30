import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as view from '../src/lib/services/reportView.ts';
import type { DayRow, ReportDay, RunState, SourceCell } from '../src/lib/types/admin.ts';

const NOW = new Date('2026-12-30T13:12:00Z'); // 8:12 AM Eastern

const day = (extra: Partial<ReportDay> = {}): ReportDay => ({
	date: '2026-12-30',
	state: 'live',
	level: 'good',
	problems: [],
	invalid: [],
	published_at: '2026-12-30T03:14:21-05:00',
	items: 1377,
	cost_usd: 0.8512,
	hero_url: null,
	page_url: '',
	replay_url: null,
	categories: [],
	...extra
});

const run = (extra: Partial<RunState> = {}): RunState => ({
	state: 'idle',
	step: null,
	started_at: null,
	html_url: null,
	report_date: null,
	typical_seconds: null,
	attention: [],
	error: null,
	...extra
});

const row = (extra: Partial<DayRow> = {}): DayRow => ({
	date: '2026-12-30',
	state: 'live',
	level: 'good',
	problems: [],
	items: 5,
	hero_url: null,
	cost_usd: null,
	rerun: false,
	hero_edited: false,
	...extra
});

test('dates are days, whatever the time zone', () => {
	assert.equal(view.dayTitle('2026-12-30', NOW), 'Wednesday, December 30');
	assert.equal(view.dayTitle('2025-12-30', NOW), 'Tuesday, December 30, 2025');
	assert.equal(view.phoneTitle('2026-12-30', NOW), 'Wed, December 30');
	assert.equal(view.rowDate('2026-12-30', NOW), 'Wed, Dec 30');
	assert.equal(view.recentDate('2026-12-27'), 'Sun 27');
});

test('a problem is never headed as plain Live', () => {
	assert.deepEqual(view.headline(day()), { text: 'Live', tone: 'ok', icon: 'ok' });
	assert.equal(view.headline(day({ level: 'warn' })).tone, 'low');
	assert.deepEqual(view.headline(day({ level: 'bad' })), {
		text: 'Live, with problems',
		tone: 'bad',
		icon: 'failed'
	});
});

test('what was not published is said, not shown as zero', () => {
	assert.equal(view.publishedText(day(), NOW), 'Published 3:14 AM, 1,377 items, $0.85');
	assert.equal(
		view.publishedText(day({ published_at: null, items: null, cost_usd: null }), NOW),
		'Publish time unknown, item count unknown, cost unknown'
	);
	assert.equal(
		view.publishedText(day({ date: '2026-12-29' }), NOW),
		'Published Dec 30 at 3:14 AM, 1,377 items, $0.85'
	);
	assert.equal(view.costText(0), '$0.00');
	assert.equal(view.costText(null), 'Unknown');
});

test('the notice about today', () => {
	const old = day({ date: '2026-12-29' });
	const notice = (d: ReportDay | null, r: RunState | null, now = NOW) =>
		view.todayNotice('2026-12-30', d, r, now)?.text ?? null;

	assert.equal(notice(day(), run()), null);
	assert.equal(notice(old, run(), new Date('2026-12-30T06:00:00Z')), "Today's run starts at 3:00 AM");
	assert.equal(notice(old, run()), "Today's report is not published yet");
	assert.equal(notice(old, run({ state: 'failed' })), "Today's report is not published. The newest run failed");
	assert.equal(
		notice(old, run({ state: 'unknown' })),
		"Today's report is not published yet. GitHub could not be read, so a run may be working on it"
	);
	assert.equal(notice(old, null), "Today's report is not published yet");
	assert.equal(notice(old, run({ state: 'queued' })), 'A run is waiting to start');
	const running = run({
		state: 'running',
		step: 'Run pipeline',
		started_at: '2026-12-30T13:00:00Z',
		typical_seconds: 2700
	});
	assert.equal(
		notice(old, running),
		'Running now: Run pipeline, 12 min so far. Recent runs took about 45 min'
	);
	assert.match(notice(day(), running) ?? '', /^Running now/);
});

test('a day in the list', () => {
	const state = (extra: Partial<DayRow>) => view.rowState(row(extra)).text;
	assert.equal(state({}), 'Live');
	assert.equal(state({ level: 'warn', problems: ['Reddit was cut short'] }), 'Live. Reddit was cut short');
	assert.equal(state({ state: 'none', level: 'bad' }), 'No report');
	assert.equal(state({ state: 'pending', level: 'none' }), 'Not published yet');
	assert.equal(view.recentState(row()).text, 'Good');
	assert.equal(view.recentState(row({ level: 'bad', problems: ['Twitter is missing', 'x'] })).text, 'Twitter is missing');
	assert.equal(view.recentState(row({ state: 'none', level: 'bad' })).text, 'No report');
});

test('counts in the grid', () => {
	assert.equal(view.shortCount(0), '0');
	assert.equal(view.shortCount(999), '999');
	assert.equal(view.shortCount(1049), '1.0k');
	assert.equal(view.shortCount(12345), '12k');
});

test('each kind of cell looks different', () => {
	const cell = (status: SourceCell['status'], count: number | null = 5, usual: number | null = 10) =>
		view.cellLook({ status, count, usual });
	assert.deepEqual(cell('ok', 10), { kind: 'fine', shade: 0.42 });
	assert.deepEqual(cell('ok', 25), { kind: 'fine', shade: 0.42 });
	assert.deepEqual(cell('ok', 5), { kind: 'fine', shade: 0.26 });
	assert.deepEqual(cell('ok', 0), { kind: 'fine', shade: 0.1 });
	assert.deepEqual(cell('expected', 0), { kind: 'fine', shade: 0.1 });
	assert.deepEqual(cell('ok', 5, null), { kind: 'plain', shade: 0 });
	assert.deepEqual(cell('ok', 0, 0), { kind: 'fine', shade: 0.42 });
	const kinds = ['failed', 'low', 'cut_short', 'unknown'].map((s) => cell(s as SourceCell['status']).kind);
	assert.deepEqual(kinds, ['failed', 'low', 'cut', 'unknown']);
	assert.equal(view.cellLook(null).kind, 'none');
});

test('a cell says in words what its colour means', () => {
	const cell = { status: 'low', count: 12, usual: 706 } as const;
	assert.equal(view.cellTitle('Twitter', '2026-12-29', cell, NOW), 'Twitter, Tue, Dec 29: 12, far below the usual 706');
	assert.equal(view.cellTitle('News', '2026-12-29', null, NOW), 'News, Tue, Dec 29: no report');
	assert.equal(
		view.cellTitle('News', '2026-12-29', { status: 'unknown', count: null, usual: 70 }, NOW),
		'News, Tue, Dec 29: unknown'
	);
	assert.equal(
		view.cellTitle('News', '2026-12-29', { status: 'ok', count: 60, usual: 70 }, NOW),
		'News, Tue, Dec 29: 60, usual 70'
	);
});

test('the newest problem is opened first', () => {
	const ok = { status: 'ok', count: 5, usual: 5 } as const;
	const bad = { status: 'cut_short', count: 5, usual: 5 } as const;
	const grid = {
		dates: ['2026-12-18', '2026-12-19', '2026-12-20'],
		sources: [
			{ name: 'news', label: 'News', cells: [bad, ok, ok] },
			{ name: 'reddit', label: 'Reddit', cells: [ok, bad, null] }
		]
	};
	assert.deepEqual(view.newestProblem(grid), { source: 'reddit', date: '2026-12-19' });
	assert.equal(view.newestProblem({ dates: ['2026-12-18'], sources: [{ name: 'news', label: 'News', cells: [ok] }] }), null);
});

test('"nothing needs attention" is only said when everything was read', () => {
	assert.deepEqual(view.allClear([], []), { clear: true, text: 'Nothing needs attention' });
	assert.deepEqual(view.allClear(['the OpenRouter balance'], []), {
		clear: false,
		text: 'Nothing found, but the OpenRouter balance could not be checked'
	});
	assert.equal(
		view.allClear(['the SocialData balance', 'the OpenRouter balance'], ['the daily run']).text,
		'Nothing found, but the daily run, the SocialData balance and the OpenRouter balance could not be checked'
	);
});

test('a run for another date is not taken for today\'s', () => {
	const text = (state: RunState['state']) =>
		view.todayNotice('2026-12-30', null, run({ state, report_date: '2026-12-28' }), NOW)?.text;
	assert.equal(text('running'), 'Running now for Dec 28');
	assert.equal(text('queued'), 'A run for Dec 28 is waiting to start');
});
