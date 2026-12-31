import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as view from '../src/lib/services/heroView.ts';
import type { HeroDraft, HeroPage } from '../src/lib/types/admin.ts';

const draft = (number: number, extra: Partial<HeroDraft> = {}): HeroDraft => ({
	id: `2026-12-30-00${number}`,
	date: '2026-12-30',
	number,
	mode: 'edit',
	instructions: 'Remove the boxes.',
	start: { kind: 'live' },
	created_at: '2026-12-30T13:58:00+00:00',
	sha256: `sha${number}`,
	changed: 0.0484,
	url: '',
	highlight_url: '',
	page_url: '',
	is_live: false,
	live_changed: false,
	...extra
});

const page = (extra: Partial<HeroPage> = {}): HeroPage => ({
	date: '2026-12-30',
	report: true,
	live: null,
	versions: [],
	drafts: [],
	attempt: null,
	publish: null,
	checked_at: '2026-12-30T13:58:00+00:00',
	...extra
});

test('times are Eastern', () => {
	assert.equal(view.easternTime('2026-12-30T13:58:00+00:00'), '8:58 AM');
	assert.equal(view.easternTime('2026-07-01T13:58:00Z'), '9:58 AM');
});

test('a report date is that date everywhere, with the year only when it is another one', () => {
	const now = new Date('2026-12-31T04:00:00Z');
	assert.equal(view.longDate('2026-12-30', now), 'December 30');
	assert.equal(view.longDate('2025-12-30', now), 'December 30, 2025');
	assert.equal(view.shortDate('2026-01-02', now), 'Jan 2');
	// 11 PM on New Year's Eve in New York is already next year in UTC.
	assert.equal(view.longDate('2026-12-31', new Date('2027-01-01T04:00:00Z')), 'December 31');
});

test('elapsed time', () => {
	assert.equal(view.elapsed(7), '0:07');
	assert.equal(view.elapsed(84), '1:24');
	assert.equal(view.elapsed(3725), '1:02:05');
});

test('how much changed, compared with what the draft started from', () => {
	assert.equal(view.changedText(draft(1)), 'Draft 1 changed 5% of the image');
	assert.equal(
		view.changedText(draft(2, { changed: 0.03, start: { kind: 'draft', number: 1 } })),
		'Draft 2 changed 3% of Draft 1'
	);
	assert.equal(
		view.changedText(draft(3, { changed: 0.5, start: { kind: 'version', commit: 'a' } })),
		'Draft 3 changed 50% of the earlier version'
	);
	assert.equal(view.changedText(draft(1, { changed: 0.0004 })), 'Draft 1 changed less than 1% of the image');
	assert.equal(view.changedText(draft(1, { mode: 'new', changed: null, start: null })), 'Draft 1 is a new image');
});

test('where a published hero came from', () => {
	const at = '2026-12-30T08:14:00Z';
	const say = (made_by: string, subject = '', made_at: string | null = at) =>
		view.originText({ made_by, made_at, subject } as never, '2026-12-30');
	assert.equal(say('pipeline'), 'Made with the report, published 3:14 AM');
	assert.equal(say('panel'), 'Published from this panel at 3:14 AM');
	assert.equal(say('other', 'Remove white boxes'), '3:14 AM. Remove white boxes');
	assert.equal(say('unknown', '', null), 'Its history could not be read');
	assert.equal(say('panel', '', '2026-12-31T14:00:00Z'), 'Published from this panel on Dec 31 at 9:00 AM');
});

test('the draft to show: the newest one that is not live yet', () => {
	assert.equal(view.draftToShow(page())?.number, undefined);
	const drafts = [draft(3, { is_live: true }), draft(2), draft(1)];
	assert.equal(view.draftToShow(page({ drafts }))?.number, 2);
	assert.equal(view.draftToShow(page({ drafts }), 1)?.number, 1);
	assert.equal(view.draftToShow(page({ drafts }), 9)?.number, 2);
});

test('publishing goes through three steps', () => {
	const steps = (state: string) =>
		view.publishSteps({ state } as never).map((s) => `${s.name}:${s.state}`);
	assert.deepEqual(steps('saving'), ['Saving:now', 'Deploying:next', 'Live:next']);
	assert.deepEqual(steps('deploying'), ['Saving:done', 'Deploying:now', 'Live:next']);
	assert.deepEqual(steps('live'), ['Saving:done', 'Deploying:done', 'Live:done']);
});

test('the strip names the work and leads to it', () => {
	const job = (action: string, target: string | null) =>
		view.jobText({ id: 1, action, target, started_at: null, state: 'running' }, new Date('2026-12-30T12:00:00Z'));
	assert.deepEqual(job('hero-regen', '2026-12-30-001'), {
		text: 'Making a hero draft for Dec 30',
		href: '/admin/hero?date=2026-12-30'
	});
	assert.deepEqual(job('publish-hero', '2026-12-30-001'), {
		text: 'Publishing the hero for Dec 30',
		href: '/admin/hero?date=2026-12-30'
	});
	assert.deepEqual(job('rebuild-web', null), { text: 'Rebuilding the site', href: '/admin/system' });
	assert.deepEqual(job('something-new', null), { text: 'something-new', href: null });
});
