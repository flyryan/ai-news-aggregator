import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as view from '../src/lib/services/systemView.ts';
import type { Balance, HostJob, SystemScreen } from '../src/lib/types/admin.ts';

const NOW = new Date('2026-12-30T15:15:00Z'); // 10:15 AM in the East
const LIVE = '898112af'.padEnd(40, '0');
const NEWER = 'c0ffee11'.padEnd(40, '0');

type Site = SystemScreen['site'];
const site = (extra: Partial<Site> = {}): Site => ({
	commit: LIVE,
	main: LIVE,
	error: null,
	refused: null,
	pages: { built: LIVE, waiting: 0, answered: true },
	deploy: { at: '2026-12-30T14:52:00Z', commit: LIVE, signature: 'accepted', mirror: 'pushed', ended: true },
	log_read: true,
	...extra
});
const line = (said: view.Line) => [said.tone, said.text];
const live = (extra: Partial<Site>) => line(view.liveLine(site(extra)));
const pages = (extra: Partial<Site['pages']>) =>
	line(view.pagesLine({ built: LIVE, waiting: 0, answered: true, ...extra }));
const deploy = (extra: Partial<NonNullable<Site['deploy']>>) =>
	line(view.deployLine(site({ deploy: { ...site().deploy!, ...extra } }), NOW));

test('the live version is called the newest only when GitHub said so', () => {
	assert.deepEqual(live({}), ['ok', '898112af, the newest on main']);
	assert.deepEqual(live({ main: NEWER }), ['low', '898112af. Main has a newer one, c0ffee11.']);
	assert.deepEqual(live({ main: null, error: 'x' }), [
		'none',
		'898112af. Whether it is the newest is unknown, because GitHub could not be read.'
	]);
	assert.deepEqual(live({ main: NEWER, refused: NEWER }), [
		'bad',
		'898112af. The newer c0ffee11 was refused, because its signature was not accepted.'
	]);
	assert.deepEqual(live({ commit: null }), ['none', 'Unknown. The version on the host could not be read.']);
});

test('a deploy says only what its log says', () => {
	assert.deepEqual(deploy({}), ['none', '9:52 AM, signature accepted, mirror pushed']);
	assert.deepEqual(deploy({ mirror: 'started', ended: false }), [
		'low',
		'9:52 AM, signature accepted. The log does not say that it finished.'
	]);
	assert.deepEqual(deploy({ signature: 'refused', mirror: null, ended: false }), [
		'bad',
		'9:52 AM, signature refused. Nothing was deployed.'
	]);
	assert.deepEqual(deploy({ signature: 'bypassed' })[1], '9:52 AM, signature not checked, mirror pushed');
	assert.deepEqual(deploy({ signature: null, mirror: null, ended: false })[1],
		'9:52 AM, signature unknown. The log does not say that it finished.');
	assert.equal(view.deployLine(site({ deploy: null }), NOW).text, 'Unknown. The end of the deploy log has none.');
	assert.equal(view.deployLine(site({ deploy: null, log_read: false }), NOW).text,
		'Unknown. The deploy log could not be read.');
});

test('pages of an unknown build are never called current', () => {
	assert.deepEqual(pages({}), ['ok', 'Built from 898112af. No newer page changes.']);
	assert.deepEqual(pages({ waiting: 1 }), ['low', 'Built from 898112af. 1 newer page change waits for a rebuild.']);
	assert.deepEqual(pages({ waiting: 3 })[1], 'Built from 898112af. 3 newer page changes wait for a rebuild.');
	assert.deepEqual(pages({ waiting: null }), [
		'none', 'Built from 898112af. Whether newer page changes wait is unknown.']);
	assert.deepEqual(pages({ built: null, waiting: null }), [
		'none', 'Unknown. These pages do not say what they were built from. The next rebuild adds it.']);
	assert.deepEqual(pages({ built: null, waiting: null, answered: false }), [
		'none', 'Unknown. The site did not answer.']);
});

test('the panel says whether an update is ready', () => {
	const service = (current: boolean | null, commit: string | null = LIVE) =>
		line(view.serviceLine({ current, commit }));
	assert.deepEqual(service(true), ['ok', 'Built from 898112af. No newer changes.']);
	assert.deepEqual(service(false), ['low', 'Built from 898112af. An update is ready.']);
	assert.deepEqual(service(false, null), ['low', 'Older than the site. An update is ready.']);
	assert.deepEqual(service(null), ['none', 'Unknown. It could not be compared with the host.']);
	const copy = (same: boolean | null) => line(view.panelPagesLine({ built: LIVE, same }));
	assert.deepEqual(copy(true), ['ok', 'Same as the site, built from 898112af']);
	assert.deepEqual(copy(false), ['low', 'Built from 898112af, not the same as the site. A rebuild copies them again.']);
	assert.deepEqual(copy(null), ['none', 'Unknown. They could not be compared with the site.']);
});

test('a job without a recorded end is not a success', () => {
	const said = (action: HostJob['action'], state: HostJob['state'], reason = '') => {
		const { icon, title, text } = view.jobLine({
			id: 7, action, target: null, state, reason,
			started_at: '2026-12-30T15:00:00Z', finished_at: null
		});
		return [icon, title, text];
	};
	assert.deepEqual(said('rebuild-web', 'succeeded'), ['ok', 'Site is serving', '']);
	assert.deepEqual(said('rebuild-web', 'failed', 'exit code: 1. The earlier site is still up.'), [
		'failed', 'Rebuild failed', 'exit code: 1. The earlier site is still up.']);
	assert.deepEqual(said('git-sync', 'unknown', 'The host kept no record of how it ended.'), [
		'warning', 'How the sync ended is unknown', 'The host kept no record of how it ended.']);
	assert.deepEqual(said('admin-redeploy', 'running'), [
		'spinner', 'Updating the panel', 'The panel restarts at the end. This page reconnects by itself.']);
});

const balance = (extra: Partial<Balance>): Balance => ({
	vendor: 'scrapecreators', label: 'ScrapeCreators', billing_url: 'https://billing.example', state: 'ok',
	text: '37 credits', read_at: null, last: null, note: 'About 4 days left', days_text: null,
	daily_text: '172 credits', connection: 'working', ...extra
});

test('the accounts stand in one order, and GitHub is the last', () => {
	const rows = view.accountRows(
		{
			balances: [
				balance({ vendor: 'socialdata', label: 'SocialData', text: '$7.13', daily_text: '$1.02' }),
				balance({ state: 'low' }),
				balance({ vendor: 'openrouter', label: 'OpenRouter', state: 'not_connected', text: null,
					daily_text: null, connection: 'not_set' })
			],
			github: { state: 'working', expires: '2027-03-30T12:00:00+00:00', reason: null }
		},
		NOW
	);
	assert.deepEqual(rows.map((r) => [r.name, r.use, r.balance, r.recent, r.next, r.connection.text]), [
		['ScrapeCreators', 'Reddit', '37 credits', 'About 172 a day', 'About 4 days left', 'Working'],
		['SocialData', 'Twitter', '$7.13', 'About $1.02 a day', 'About 4 days left', 'Working'],
		['OpenRouter', 'Writing and heroes', 'Unknown', 'Unknown', 'Add the key to see the balance', 'Not set'],
		['GitHub', 'Runs and publishing', null, null, 'Token expires March 30, 2027', 'Working']
	]);
	assert.deepEqual(rows.map((r) => [r.link?.label, r.link?.href]), [
		['Open billing', 'https://billing.example'],
		['Open billing', 'https://billing.example'],
		['How to add it', view.KEY_HELP],
		[undefined, undefined]
	]);
	assert.equal(rows[0].tone, 'low');
});

test('GitHub without an end date is quoted, not interpreted', () => {
	const next = (expires: string | null, state = 'working' as const, reason: string | null = null) =>
		view.githubRow({ state, expires, reason }, NOW).next;
	assert.equal(next('none'), 'GitHub reports no expiry date');
	assert.equal(next('unreadable'), 'The expiry date that GitHub reports could not be read');
	const row = (state: 'failing' | 'not_set' | 'unknown', reason: string | null) => {
		const it = view.githubRow({ state, expires: null, reason }, NOW);
		return [it.connection.text, it.connection.tone, it.next];
	};
	assert.deepEqual(row('failing', 'GitHub refused the token. (HTTP 401)'), [
		'Not working', 'bad', 'GitHub refused the token. (HTTP 401)']);
	assert.deepEqual(row('unknown', 'GitHub did not answer.'), ['Unknown', 'none', 'GitHub did not answer.']);
	assert.deepEqual(row('not_set', null), ['Not set', 'none', 'Add a token to start re-runs and read logs']);
});
