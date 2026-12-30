import { writable } from 'svelte/store';
import type {
	ActionSpec,
	ActionStatus,
	AuditEntry,
	Balance,
	CostRun,
	DayList,
	DayRuns,
	HeroPage,
	HistoryEntry,
	Job,
	LatestReport,
	ReportDay,
	Rerun,
	RerunOffer,
	Review,
	RunDetails,
	RunJob,
	RunList,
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

/** Who is signed in. */
export const getMe = () => get<{ email: string }>('/api/me');
export const getRunList = () => get<RunList>('/api/runs');
export const getRunDetails = (id: number) => get<RunDetails>(`/api/runs/${id}`);
export const getHistory = (limit: number) =>
	get<{ entries: HistoryEntry[]; more: boolean }>(`/api/history?limit=${limit}`);

export const getRunningJobs = () => get<{ jobs: Job[] }>('/api/jobs?running=1');

// --- re-runs. Every change returns what is there after it.

type Queue = { queue: Rerun[] };
const day = (date: string, path: string) => `/api/days/${encodeURIComponent(date)}${path}`;

export const getQueue = () => get<Queue>('/api/queue');
export const getRerunOffer = (date: string) => get<RerunOffer>(day(date, '/rerun'));
export const askForRerun = (date: string) => post<Queue>(day(date, '/rerun'));
export const getDayRuns = (date: string) => get<DayRuns>(day(date, '/runs'));
/** Takes a waiting entry out of the queue, or a failed one off the screen. */
export const removeRerun = (id: number) => request<Queue>(`/api/queue/${id}`, 'DELETE');

export const getReview = (id: number) => get<Review>(`/api/reviews/${id}`);
export const discardReview = (id: number) => request<Review>(`/api/reviews/${id}`, 'DELETE');
/** Names both reports that were on the screen; the service refuses any others. */
export const publishReview = (id: number, reportId: string, liveId: string) =>
	post<Review>(`/api/reviews/${id}/publish`, { report_id: reportId, live_id: liveId });
/** Still wanted next to a live report that changed after the run started. */
export const keepReview = (id: number, liveId: string) =>
	post<Review>(`/api/reviews/${id}/keep`, { live_id: liveId });
/** Back to the hero that the run made. */
export const undoReviewHero = (id: number) =>
	request<Review>(`/api/reviews/${id}/hero`, 'DELETE');

// --- heroes. Every call returns the whole screen as it is after the call.
// `review` names the re-run whose report the hero is for, if it is not the live one.

const hero = (date: string, path = '') => `/api/heroes/${encodeURIComponent(date)}${path}`;

export const getHero = (date: string, review: string | null = null) =>
	get<HeroPage>(hero(date, review ? `?review=${encodeURIComponent(review)}` : ''));

export const makeHeroDraft = (
	date: string,
	draft: {
		mode: 'edit' | 'new';
		instructions: string;
		start_from: string;
		review: string | null;
	}
) => post<HeroPage>(hero(date, '/drafts'), draft);

export const discardHeroDraft = (date: string, number: number) =>
	request<HeroPage>(hero(date, `/drafts/${number}`), 'DELETE');

/** Still wanted next to a live hero that changed after the draft was made. */
export const keepHeroDraft = (date: string, number: number, liveSha: string) =>
	post<HeroPage>(hero(date, `/drafts/${number}/keep`), { live_sha256: liveSha });

/** Put a draft into the re-run's report, which stays unpublished. */
export const useHeroDraft = (date: string, number: number, draftSha: string) =>
	post<HeroPage>(hero(date, `/drafts/${number}/use`), { draft_sha256: draftSha });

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
