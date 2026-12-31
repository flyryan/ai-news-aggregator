export type Tone = 'ok' | 'low' | 'bad' | 'none';

export type SourceStatus = 'ok' | 'expected' | 'cut_short' | 'low' | 'failed' | 'unknown';

/** One source of one report. Counts are null when none was published. */
export interface SourcePart {
	name: string;
	label: string;
	count: number | null;
	/** The median of the same weekday. Null with too little history. */
	usual: number | null;
	status: SourceStatus;
	/** What is wrong, in sentences. */
	reasons: string[];
	/** What is worth knowing and not wrong. */
	notes: string[];
	no_credit: boolean;
}

export interface CategoryColumn {
	name: string;
	label: string;
	count: number | null;
	usual: number | null;
	/** The worst of its parts. */
	status: SourceStatus;
	parts: SourcePart[];
}

export interface ReportDay {
	date: string;
	state: 'live';
	level: 'good' | 'warn' | 'bad';
	problems: string[];
	/** Why the report fails the pipeline's own check. */
	invalid: string[];
	published_at: string | null;
	items: number | null;
	cost_usd: number | null;
	hero_url: string | null;
	/** The report on the public site. */
	page_url: string;
	replay_url: string | null;
	categories: CategoryColumn[];
}

export interface DayRow {
	date: string;
	/** "pending": today, still without a report. "none": a date that has none. */
	state: 'live' | 'pending' | 'none';
	level: 'good' | 'warn' | 'bad' | 'none';
	problems: string[];
	items: number | null;
	hero_url: string | null;
	cost_usd: number | null;
	rerun: boolean;
	hero_edited: boolean;
}

export interface DayList {
	days: DayRow[];
	more: boolean;
	/** False when git could not say which days were re-run or edited. */
	marks_read: boolean;
}

export interface AttentionItem {
	title: string;
	text: string;
	level: 'warn' | 'bad';
	links: { label: string; href: string; external: boolean }[];
	/** The date that a re-run could repair. */
	rerun: string | null;
}

export interface Balance {
	vendor: string;
	label: string;
	billing_url: string;
	/** "unjudged": read, but the daily use is not known yet. */
	state: 'ok' | 'low' | 'empty' | 'unjudged' | 'unknown' | 'not_connected';
	/** Null unless it is current. `last` holds an older reading. */
	text: string | null;
	read_at: string | null;
	last: { text: string; read_at: string } | null;
	note: string;
	days_text: string | null;
	daily_text: string | null;
	/** Whether the vendor accepts the key. */
	connection: Connection;
}

export interface TodayScreen {
	today: string;
	/** The newest report, which may be an earlier day's. */
	day: ReportDay | null;
	attention: AttentionItem[];
	/** What could not be checked, so its silence means nothing. */
	unchecked: string[];
	balances: Balance[];
	recent: DayRow[];
}

/** The daily run, as GitHub tells it. */
export interface RunState {
	state: 'running' | 'queued' | 'failed' | 'idle' | 'unknown';
	step: string | null;
	started_at: string | null;
	html_url: string | null;
	/** Which report the run makes. Null when GitHub does not say. */
	report_date: string | null;
	typical_seconds: number | null;
	attention: AttentionItem[];
	error: string | null;
}

export type SourceCell = Pick<SourcePart, 'count' | 'usual' | 'status'>;

export interface SourceGrid {
	dates: string[];
	/** A null cell: no report that day, which is not the same as nothing collected. */
	sources: { name: string; label: string; cells: (SourceCell | null)[] }[];
}

export interface SourceDay {
	source: string;
	label: string;
	date: string;
	published: boolean;
	count: number | null;
	count_text: string | null;
	usual: number | null;
	status: SourceStatus;
	reasons: string[];
	notes: string[];
	/** Which feeds, subreddits or accounts contributed. The absent ones are the diagnosis. */
	feeds: { name: string; count: number }[];
	/** Accounts that could not be read because they are gone or private. */
	gone: string[];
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

/** One of the three jobs of the System screen. Its number is null when it was
 * started somewhere else, such as by the nightly sync. */
export interface HostJob {
	id: number | null;
	action: 'rebuild-web' | 'git-sync' | 'admin-redeploy';
	target: null;
	/** "unknown": it ended, and the host kept no record of how. */
	state: 'running' | 'succeeded' | 'failed' | 'unknown';
	reason: string;
	started_at: string | null;
	finished_at: string | null;
}

/** Null means that it could not be read, never that all is well. */
export interface SystemScreen {
	site: {
		/** What the host has, and the newest on main. */
		commit: string | null;
		main: string | null;
		/** Why GitHub did not say what main has. */
		error: string | null;
		/** The newest commit, when its signature was not accepted. */
		refused: string | null;
		pages: { built: string | null; waiting: number | null; answered: boolean };
		deploy: {
			at: string;
			commit: string | null;
			signature: 'accepted' | 'refused' | 'bypassed' | null;
			mirror: 'pushed' | 'started' | null;
			ended: boolean;
		} | null;
		log_read: boolean;
	};
	panel: {
		service: { current: boolean | null; commit: string | null };
		pages: { built: string | null; same: boolean | null };
	};
	jobs: Record<SystemButton, HostJob | null>;
	attention: AttentionItem[];
	unchecked: string[];
}

export type SystemButton = 'rebuild' | 'sync' | 'update-panel';

export interface Accounts {
	balances: Balance[];
	github: {
		state: Connection;
		/** A time, "none" when GitHub reported no end, or "unreadable". */
		expires: string | null;
		reason: string | null;
	};
}

export type Connection = 'working' | 'failing' | 'not_set' | 'unknown';

/** What a draft was made from. */
export type HeroStart =
	| { kind: 'live' }
	| { kind: 'draft'; number: number }
	| { kind: 'version'; commit: string };

export interface HeroOrigin {
	url: string;
	made_by: 'pipeline' | 'panel' | 'rerun' | 'other' | 'unknown';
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
	/** The re-run that a hero draft is for. */
	inputs?: { review?: string };
	started_at: string | null;
	state: string;
}

/** One re-run, from the queue to its end. */
export interface Rerun {
	id: number;
	/** "2026-12-29-001" */
	name: string;
	date: string;
	state:
		| 'waiting'
		| 'starting'
		| 'running'
		| 'fetching'
		| 'ready'
		| 'saving'
		| 'deploying'
		| 'unknown'
		| 'live'
		| 'replaced'
		| 'discarded'
		| 'removed'
		| 'expired'
		| 'failed'
		| 'invalid';
	/** Why it waits, or why it ended. */
	reason: string | null;
	asked_at: string;
	by: string;
	run_id: number | null;
	html_url: string | null;
	/** GitHub's own word for the state of the run. */
	on_github: string | null;
	phase: 'preparing' | 'working' | 'finishing' | null;
	began: string | null;
	ended: string | null;
	seconds: number | null;
	cost_usd: number | null;
}

export interface RerunOffer {
	date: string;
	/** What runs or waits before it, as "Dec 29". */
	ahead: string[];
	/** Why it would not start right away. */
	hold: string | null;
	error: string | null;
	/** Whether the date has a report now. */
	live: boolean;
	costs: { runs: number; newest: boolean; low: number; high: number } | null;
	reddit: { daily: string | null; left: string | null };
}

export interface DayRun {
	id: number;
	began: string;
	/** Null: started on GitHub by hand. */
	by: 'schedule' | 'watchdog' | 'panel' | null;
	result: Rerun['state'] | 'queued' | 'cancelled' | 'published' | 'unpublished' | 'publishing';
	/** Sources without anything, or with too little. Null when it is unknown. */
	missing: { without: string[]; little: string[] } | null;
	seconds: number | null;
	cost_usd: number | null;
	html_url: string;
}

/** A run on the Activity screen, which lists every date. */
export interface ActivityRun extends Omit<DayRun, 'result'> {
	/** The report it was for. Null when nothing says so. */
	date: string | null;
	/** "unknown": it was going on when GitHub last answered. */
	result: DayRun['result'] | 'unknown';
}

export interface RunList {
	/** Null when GitHub could not be read and there is no earlier copy. */
	runs: ActivityRun[] | null;
	/** Schedule entries that ended within seconds, as they should. */
	hidden: number;
	/** When GitHub gave this list. */
	read_at: string | null;
	error: string | null;
}

export interface RunDetails {
	jobs: RunJob[];
	/** Why it failed. Null when it did not. */
	reason: string | null;
	/** The step that failed, or the run. */
	href: string;
	/** The end of the log of a failed run. Null when it was not read. */
	log: string[] | null;
	log_error: string | null;
}

/** Something that somebody did here. */
export interface HistoryEntry {
	/** Null for what was done before the panel had jobs. Its end was not recorded. */
	id: number | null;
	action: string;
	target: string | null;
	inputs: Record<string, unknown>;
	principal: string;
	started_at: string;
	finished_at: string | null;
	state: string;
	reason: string;
}

export interface DayRuns {
	runs: DayRun[];
	usual_seconds: [number, number] | null;
	error: string | null;
}

type ReviewSource = Pick<SourcePart, 'count' | 'status' | 'reasons'>;

export interface Review extends Rerun {
	/** Why the last attempt to publish it did not work. */
	publish_error: string | null;
	/** Null once there is nothing to compare any more. */
	report: {
		id: string;
		live_id: string;
		live_changed: boolean;
		sources: { name: string; label: string; live: ReviewSource | null; new: ReviewSource }[];
		live: {
			published_at: string | null;
			hero_url: string | null;
			items: number | null;
			stories: string[];
		} | null;
		new: {
			items: number | null;
			problems: string[];
			stories: string[];
			hero_url: string | null;
			hero_edited: boolean;
		};
		page_url: string;
	} | null;
}
