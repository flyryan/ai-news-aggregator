import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { get } from 'svelte/store';
import * as api from '../src/lib/services/adminApi.ts';

let sent: { path: string; init: RequestInit }[] = [];

function answer(status: number, body: unknown = {}) {
	sent = [];
	globalThis.fetch = (async (path: string, init: RequestInit = {}) => {
		sent.push({ path, init });
		return new Response(typeof body === 'string' ? body : JSON.stringify(body), { status });
	}) as typeof fetch;
}

const calls: [string, string, () => Promise<unknown>][] = [
	['read', 'GET', () => api.getToday()],
	['change', 'POST', () => api.askForRerun('2026-01-02')],
	['delete', 'DELETE', () => api.discardReview(7)]
];

beforeEach(() => api.signInExpired.set(false));

for (const [name, method, call] of calls) {
	test(`${name}: says it is a background request, so Access answers 401 and not a redirect`, async () => {
		answer(200, { latest: null });
		await call();
		assert.equal(sent.length, 1);
		assert.equal(sent[0].init.method ?? 'GET', method);
		assert.equal(new Headers(sent[0].init.headers).get('X-Requested-With'), 'XMLHttpRequest');
		assert.equal(get(api.signInExpired), false);
	});

	test(`${name}: 401 is an expired sign-in, even when the body is Access's own page`, async () => {
		answer(401, '<html>Access</html>');
		await assert.rejects(call, (e: Error & { status?: number }) => {
			assert.equal(e.status, 401);
			assert.match(e.message, /sign-in expired/);
			return true;
		});
		assert.equal(get(api.signInExpired), true);
	});

	test(`${name}: other failures are not an expired sign-in and keep their reason`, async () => {
		answer(403, { detail: 'Not an authorized operator.' });
		await assert.rejects(call, /Not an authorized operator/);
		answer(500, 'boom');
		await assert.rejects(call, /500/);
		assert.equal(get(api.signInExpired), false);
	});
}

test('typed text is sent as JSON in the body and never in the address', async () => {
	answer(200, {});
	const typed = 'Remove "the" box & #1?\n';
	await api.makeHeroDraft('2026-01-02', { mode: 'edit', instructions: typed, start_from: 'live', review: null });
	assert.equal(sent[0].path, '/api/heroes/2026-01-02/drafts');
	assert.equal(new Headers(sent[0].init.headers).get('Content-Type'), 'application/json');
	assert.equal(JSON.parse(sent[0].init.body as string).instructions, typed);
});

test('publishing names the two images that were on the screen', async () => {
	answer(200, {});
	await api.publishHeroDraft('2026-01-02', 3, 'draft-sha', 'live-sha');
	assert.equal(sent[0].path, '/api/heroes/2026-01-02/drafts/3/publish');
	assert.deepEqual(JSON.parse(sent[0].init.body as string), {
		draft_sha256: 'draft-sha',
		live_sha256: 'live-sha'
	});
});

test('publishing a re-run names the two reports that were on the screen', async () => {
	answer(200, {});
	await api.publishReview(7, 'new-id', 'live-id');
	assert.equal(sent[0].path, '/api/reviews/7/publish');
	assert.deepEqual(JSON.parse(sent[0].init.body as string), {
		report_id: 'new-id',
		live_id: 'live-id'
	});
});

test("a hero for a re-run's report is asked for by the re-run's name", async () => {
	answer(200, {});
	await api.getHero('2026-01-02', '2026-01-02-001');
	await api.getHero('2026-01-02');
	assert.deepEqual(
		sent.map((request) => request.path),
		['/api/heroes/2026-01-02?review=2026-01-02-001', '/api/heroes/2026-01-02']
	);
});
