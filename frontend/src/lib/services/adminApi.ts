import { writable } from 'svelte/store';
import type {
	ActionSpec,
	ActionStatus,
	AuditEntry,
	Balance,
	CostRun,
	DayList,
	HeroPage,
	Job,
	LatestReport,
	PreviewJob,
	ReportDay,
	RunJob,
	RunState,
	SourceDay,
	SourceGrid,
	TodayScreen,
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

async function request<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
	const response = await fetch(path, {
		method,
		credentials: 'same-origin',
		// With this header Cloudflare Access answers an expired session with 401.
		// Without it, it redirects to its login page, which fetch cannot follow.
		// The admin service also refuses API calls that lack it.
		headers: {
			'X-Requested-With': 'XMLHttpRequest',
			...(body === undefined ? {} : { 'Content-Type': 'application/json' })
		},
		body: body === undefined ? undefined : JSON.stringify(body)
	});
	if (response.status === 401) {
		signInExpired.set(true);
		throw new AdminApiError('Your sign-in expired.', 401);
	}
	if (!response.ok) {
		const problem = await response.json().catch(() => null);
		throw new AdminApiError(problem?.detail ?? `Request failed (${response.status})`, response.status);
	}
	return (await response.json()) as T;
}

const get = <T>(path: string) => request<T>(path);
const post = <T>(path: string, body?: unknown) => request<T>(path, 'POST', body);

export const getToday = () => get<TodayScreen>('/api/today');
export const getRunState = () => get<RunState>('/api/run');

/** Asks the vendors now. Today shows the stored readings. */
export const readBalances = () => get<{ balances: Balance[] }>('/api/balances');

export function getDays(problems: boolean, before?: string): Promise<DayList> {
	const params = new URLSearchParams({ problems: String(problems) });
	if (before) params.set('before', before);
	return get<DayList>(`/api/days?${params}`);
}

export const getDay = (date: string) => get<ReportDay>(`/api/days/${encodeURIComponent(date)}`);
export const getSources = (days: number) => get<SourceGrid>(`/api/sources?days=${days}`);
export const getSourceDay = (source: string, date: string) =>
	get<SourceDay>(`/api/sources/${encodeURIComponent(source)}/${encodeURIComponent(date)}`);

export const getLatest = () => get<{ latest: LatestReport | null }>('/api/dashboard/latest');
export const getCost = (days = 90) => get<{ runs: CostRun[] }>(`/api/dashboard/cost?days=${days}`);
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

// Publishing is asynchronous: the service starts aatf-promote@<job>.service
// and returns the unit; callers poll getActionStatus until it finishes.
export const promotePreview = (jobId: string) =>
	post<{ started: boolean; unit: string; files: string[] }>(
		`/api/previews/${encodeURIComponent(jobId)}/promote`
	);

export const discardPreview = (jobId: string) =>
	request<{ discarded: boolean }>(`/api/previews/${encodeURIComponent(jobId)}`, 'DELETE');

export const getRunningJobs = () => get<{ jobs: Job[] }>('/api/jobs?running=1');

// Every hero call returns the whole screen as it is after the call.
const hero = (date: string, path = '') => `/api/heroes/${encodeURIComponent(date)}${path}`;

export const getHero = (date: string) => get<HeroPage>(hero(date));

export const makeHeroDraft = (
	date: string,
	draft: { mode: 'edit' | 'new'; instructions: string; start_from: string }
) => post<HeroPage>(hero(date, '/drafts'), draft);

export const discardHeroDraft = (date: string, number: number) =>
	request<HeroPage>(hero(date, `/drafts/${number}`), 'DELETE');

/** Still wanted next to a live hero that changed after the draft was made. */
export const keepHeroDraft = (date: string, number: number, liveSha: string) =>
	post<HeroPage>(hero(date, `/drafts/${number}/keep`), { live_sha256: liveSha });

/** Names both images that were on the screen; the service refuses any others. */
export const publishHeroDraft = (
	date: string,
	number: number,
	draftSha: string,
	liveSha: string | null
) =>
	post<HeroPage>(hero(date, `/drafts/${number}/publish`), {
		draft_sha256: draftSha,
		live_sha256: liveSha
	});
