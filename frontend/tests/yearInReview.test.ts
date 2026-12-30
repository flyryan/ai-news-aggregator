import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { test } from 'node:test';
import {
	FILM_URL,
	MONTHS,
	PLAY_URL,
	clock,
	easternDate,
	promotionIsOn,
	savedPlace,
	watched
} from '../src/lib/services/yearInReview.ts';

test('hidden until the December 31 edition is published, whatever the clock says', () => {
	assert.equal(promotionIsOn('2026-12-30', new Date('2026-12-30T20:00:00Z')), false);
	// 2 AM ET on the 31st: the new day has begun, its edition is not out yet.
	assert.equal(promotionIsOn('2026-12-30', new Date('2026-12-31T07:00:00Z')), false);
	assert.equal(promotionIsOn(undefined, new Date('2026-12-31T12:00:00Z')), false);
	assert.equal(promotionIsOn('', new Date('2026-12-31T12:00:00Z')), false);
});

test('shown from the December 31 edition', () => {
	assert.equal(promotionIsOn('2026-12-31', new Date('2026-12-31T08:20:00Z')), true);
	assert.equal(promotionIsOn('2027-01-01', new Date('2027-01-01T12:00:00Z')), true);
	// A day with no edition does not switch it off.
	assert.equal(promotionIsOn('2027-01-04', new Date('2027-01-06T12:00:00Z')), true);
});

test('January 10 is the last day with it and January 11 the first without, in Eastern time', () => {
	assert.equal(promotionIsOn('2027-01-10', new Date('2027-01-11T04:59:59Z')), true);
	assert.equal(promotionIsOn('2027-01-10', new Date('2027-01-11T05:00:00Z')), false);
	assert.equal(promotionIsOn('2027-01-11', new Date('2027-01-11T08:20:00Z')), false);
	assert.equal(promotionIsOn('2027-03-01', new Date('2027-03-01T12:00:00Z')), false);
});

test('easternDate pads and crosses the year in Eastern time', () => {
	assert.equal(easternDate(new Date('2027-01-01T04:59:00Z')), '2026-12-31');
	assert.equal(easternDate(new Date('2027-01-01T05:00:00Z')), '2027-01-01');
});

test('twelve months, in order, all before 32:12 where the final film shifts', () => {
	assert.equal(MONTHS.length, 12);
	for (let i = 1; i < 12; i++) assert.ok(MONTHS[i].start > MONTHS[i - 1].start);
	assert.ok(MONTHS[11].start < 32 * 60 + 12);
	assert.equal(FILM_URL, 'https://2026.aatf.ai/');
});

test('the live server has the promotion files: it serves web/assets from git, not from the build', () => {
	const built = new URL('../static/assets/year-in-review-2026/', import.meta.url);
	const served = new URL('../../web/assets/year-in-review-2026/', import.meta.url);
	const names = readdirSync(built).sort();
	assert.ok(names.length > 0);
	assert.deepEqual(readdirSync(served).sort(), names);
	for (const name of names) {
		assert.ok(readFileSync(new URL(name, built)).equals(readFileSync(new URL(name, served))), name);
	}
});

test('the saved place is read from the shared cookie, wherever it stands', () => {
	const november = { done: false, seconds: 1213, month: 11 };
	assert.deepEqual(savedPlace('yir2026=1213.2349.11'), november);
	assert.deepEqual(savedPlace('a=1; yir2026=1213.2349.11; b=2'), november);
	assert.deepEqual(savedPlace('yir2026=done'), { done: true });
});

test('a missing or odd cookie counts as a new visitor', () => {
	for (const c of [
		'',
		'a=1',
		'yir2026=',
		'yir2026=1213',
		'yir2026=1213.2349.0',
		'yir2026=1213.2349.13',
		'yir2026=2400.2349.12',
		'yir2026=-5.2349.1',
		'yir2026=12.5.2349.1',
		'yir2026=1213.2349.11x',
		'yir2026="><script>',
		'notyir2026=1213.2349.11'
	])
		assert.equal(savedPlace(c), null, c);
});

test('the progress line fills up to the saved place and no further', () => {
	const place = savedPlace('yir2026=1213.2349.11');
	const line = MONTHS.map((_, i) => watched(i + 1, place));
	assert.deepEqual(line.slice(0, 10), Array(10).fill(1));
	assert.ok(line[10] > 0 && line[10] < 0.1);
	assert.equal(line[11], 0);
	// The film names a month a few seconds before our start time for it.
	assert.equal(watched(11, savedPlace('yir2026=1203.2349.11')), 0);
	assert.equal(watched(12, savedPlace('yir2026=1945.2349.12')), 1);
	assert.equal(watched(12, { done: true }), 1);
	assert.equal(watched(1, null), 0);
});

test('the clock and the auto-start address', () => {
	assert.equal(clock(1213), '20:13');
	assert.equal(clock(84), '1:24');
	assert.equal(clock(605), '10:05');
	assert.equal(PLAY_URL, 'https://2026.aatf.ai/#play');
});
