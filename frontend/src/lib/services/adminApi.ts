import { writable } from 'svelte/store';
import type {
	ActionSpec,
	ActionStatus,
	AuditEntry,
	Balance,
	CostRun,
	HealthSeries,
	LatestReport,
	PreviewJob,
	RunJob,
	SourceDayDetail,
	WorkflowRun
} from '$lib/types/admin';

/** Thrown for any non-OK response so callers can show the real reason. */
export class AdminApiError extends Error {
	readonly status: number;

	constructor(message: string, status: number) {
		super(message);
		this.name = 'AdminApiError';
		this.status = status;
	}
}

/** Set once any call finds the sign-in gone. The page then offers to sign in. */
export const signInExpired = writable(false);

async function request<T>(path: string, method = 'GET'): Promise<T> {
	const response = await fetch(path, {
		method,
		credentials: 'same-origin',
		// With this header Cloudflare Access answers an expired session with 401.
		// Without it, it redirects to its login page, which fetch cannot follow.
		// The admin service also refuses API calls that lack it.
		headers: { 'X-Requested-With': 'XMLHttpRequest' }
	});
	if (response.status === 401) {
		signInExpired.set(true);
		throw new AdminApiError('Your sign-in expired.', 401);
	}
	if (!response.ok) {
		const body = await response.json().catch(() => null);
		throw new AdminApiError(body?.detail ?? `Request failed (${response.status})`, response.status);
	}
	return (await response.json()) as T;
}

const get = <T>(path: string) => request<T>(path);
const post = <T>(path: string) => request<T>(path, 'POST');

export const getLatest = () => get<{ latest: LatestReport | null }>('/api/dashboard/latest');
export const getHealth = (days = 90) => get<HealthSeries>(`/api/dashboard/health?days=${days}`);
export const getCost = (days = 90) => get<{ runs: CostRun[] }>(`/api/dashboard/cost?days=${days}`);
export const getSourceDay = (source: string, date: string) =>
	get<SourceDayDetail>(
		`/api/dashboard/source-day?source=${encodeURIComponent(source)}&date=${encodeURIComponent(date)}`
	);

export const getBalances = () => get<{ balances: Balance[] }>('/api/dashboard/balances');
export const getRuns = (limit = 30) =>
	get<{ runs: WorkflowRun[]; error?: string }>(`/api/dashboard/runs?limit=${limit}`);
export const getRunJobs = (runId: number) =>
	get<{ jobs: RunJob[] }>(`/api/dashboard/runs/${runId}/jobs`);
export const getRunLogs = (runId: number, lines = 400) =>
	get<{ run_id: number; lines: string[] }>(`/api/dashboard/runs/${runId}/logs?lines=${lines}`);
export const getActions = () => get<{ actions: ActionSpec[] }>('/api/actions');
export const getAudit = (limit = 50) => get<{ actions: AuditEntry[] }>(`/api/audit?limit=${limit}`);

export const runAction = (action: string, arg?: string) =>
	post<{ unit: string; started: boolean }>(
		`/api/actions/${action}${arg ? `?arg=${encodeURIComponent(arg)}` : ''}`
	);

export const getActionStatus = (unit: string) =>
	get<ActionStatus>(`/api/actions/status/${encodeURIComponent(unit)}`);

export const getActionLogs = (unit: string, lines = 200) =>
	get<{ unit: string; lines: string[] }>(
		`/api/actions/logs/${encodeURIComponent(unit)}?lines=${lines}`
	);

export const dispatchPipeline = (targetDate?: string, commitOutputs = false) => {
	const params = new URLSearchParams({ commit_outputs: String(commitOutputs) });
	if (targetDate) params.set('target_date', targetDate);
	return post<{ dispatched: boolean }>(`/api/pipeline/dispatch?${params}`);
};

export const getPreviews = () => get<{ previews: PreviewJob[] }>('/api/previews');

export const createPreview = (kind: 'hero' | 'report', date: string) =>
	post<{ job_id: string }>(`/api/previews?kind=${kind}&date=${encodeURIComponent(date)}`);

// Publishing is asynchronous: the service starts aatf-promote@<job>.service
// and returns the unit; callers poll getActionStatus until it finishes.
export const promotePreview = (jobId: string) =>
	post<{ started: boolean; unit: string; files: string[] }>(
		`/api/previews/${encodeURIComponent(jobId)}/promote`
	);

export const discardPreview = (jobId: string) =>
	request<{ discarded: boolean }>(`/api/previews/${encodeURIComponent(jobId)}`, 'DELETE');
