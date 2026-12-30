import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { test } from 'node:test';
import {
	FILM_URL,
	MONTHS,
	easternDate,
	promotionIsOn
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
