export interface HealthAnomaly {
	date: string;
	source: string;
	count: number;
	baseline: number;
	weekday: string;
	ratio: number;
	detail: string;
}

export interface HealthSeries {
	sources: string[];
	dates: string[];
	/** null means no report published that day — not "collected nothing". */
	series: Record<string, (number | null)[]>;
	anomalies: HealthAnomaly[];
}

export interface CostRun {
	date: string;
	cost_usd: number;
	llm_calls: number;
	input_tokens: number;
	output_tokens: number;
	items: number;
	status: string;
	duration_ms: number;
	/** false = reconstructed offline; timings are not measurements. */
	timings_measured: boolean;
}

export interface BalanceHistoryPoint {
	ts: string;
	balance: number;
	balance_usd: number | null;
}

export interface Balance {
	vendor: string;
	label: string;
	unit: string;
	balance: number | null;
	error: string;
	history: BalanceHistoryPoint[];
	burn_per_day: number | null;
	days_remaining: number | null;
	urgent: boolean;
}

export interface WorkflowRun {
	id: number;
	run_number: number;
	status: string;
	conclusion: string | null;
	event: string;
	display_title: string | null;
	actor: string | null;
	head_sha: string | null;
	created_at: string;
	updated_at: string;
	html_url: string;
	run_attempt: number;
	duration_seconds: number;
	/** The ET calendar date the run nominally reports on. */
	report_date: string | null;
	/** Whether web/data/<report_date>/summary.json exists. */
	published: boolean;
	/** Total LLM cost from that date's replay index, when one exists. */
	cost_usd: number | null;
	/** false = a schedule-gate no-op, not a real pipeline run. */
	did_real_work: boolean;
}

export interface RunStep {
	name: string;
	status: string;
	conclusion: string | null;
	duration_seconds: number | null;
}

export interface RunJob {
	id: number;
	name: string;
	status: string;
	conclusion: string | null;
	started_at: string | null;
	completed_at: string | null;
	duration_seconds: number | null;
	html_url: string;
	steps: RunStep[];
}

export interface LatestReport {
	date: string;
	total_items: number;
	categories: Record<string, { count: number; file_size: number }>;
	topics: number;
	generated_at: string | null;
	has_replay: boolean;
}

export interface ActionSpec {
	name: string;
	description: string;
	needs_arg: boolean;
	danger: 'low' | 'medium' | 'high';
}

export interface ActionStatus {
	unit: string;
	active_state: string;
	result: string;
	exit_code: number | null;
	finished: boolean;
	succeeded: boolean;
}

export interface AuditEntry {
	id: number;
	ts: string;
	principal: string;
	action: string;
	target: string | null;
	outcome: string;
	detail: string;
}

export interface PreviewJob {
	job_id: string;
	kind: 'report';
	date: string;
	created_at: string;
	size_bytes: number;
	url: string;
}

export interface SourceFeed {
	name: string;
	count: number;
}

export interface SourceDayDetail {
	source: string;
	date: string;
	published: boolean;
	count: number | null;
	status: string | null;
	error: string | null;
	display_name: string;
	baseline: number | null;
	weekday: string | null;
	ratio: number | null;
	anomalous: boolean;
	/** Which upstream feeds contributed. The absent ones are the diagnosis. */
	feeds: SourceFeed[];
	sample_titles: string[];
	report_url: string | null;
	replay_url: string | null;
	note: string | null;
}

/** What a draft was made from. */
export type HeroStart =
	| { kind: 'live' }
	| { kind: 'draft'; number: number }
	| { kind: 'version'; commit: string };

export interface HeroOrigin {
	url: string;
	made_by: 'pipeline' | 'panel' | 'other' | 'unknown';
	made_at: string | null;
	subject: string;
}

export interface HeroDraft {
	id: string;
	date: string;
	number: number;
	/** "edit" changed an image; "new" generated one. */
	mode: 'edit' | 'new';
	instructions: string;
	/** Null for a new image. */
	start: HeroStart | null;
	created_at: string;
	sha256: string;
	/** Share of the starting image that changed, 0 to 1. Null for a new image. */
	changed: number | null;
	url: string;
	highlight_url: string | null;
	/** The report with this draft in place. */
	page_url: string;
	is_live: boolean;
	/** The live hero is no longer the one this draft was compared with. */
	live_changed: boolean;
}

export interface HeroAttempt {
	job: number;
	state: 'making' | 'failed' | 'unknown';
	reason: string;
	elapsed: number;
	number: number;
	mode: 'edit' | 'new';
	instructions: string;
	start_from: string;
}

export interface HeroPublish {
	job: number;
	number: number;
	/** "live" only after the public site returned the new image. */
	state: 'saving' | 'deploying' | 'live' | 'replaced' | 'failed' | 'unknown';
	reason: string;
	elapsed: number;
}

export interface HeroPage {
	date: string;
	report: boolean;
	live: (HeroOrigin & { sha256: string }) | null;
	/** Earlier published heroes of this date. Null when they cannot be read. */
	versions: (HeroOrigin & { commit: string })[] | null;
	drafts: HeroDraft[];
	/** The last request for a draft, while it runs or if it made none. */
	attempt: HeroAttempt | null;
	publish: HeroPublish | null;
	checked_at: string;
}

export interface Job {
	id: number | null;
	action: string;
	target: string | null;
	started_at: string | null;
	state: string;
}
