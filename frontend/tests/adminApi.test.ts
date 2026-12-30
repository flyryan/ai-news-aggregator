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
	['read', 'GET', () => api.getLatest()],
	['change', 'POST', () => api.runAction('git-sync')],
	['delete', 'DELETE', () => api.discardPreview('hero-2026-01-02')]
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
