/** The words of the Activity screen, apart from its markup. */
import type { DayRun, HistoryEntry, RunState, RunStep, Tone } from '$lib/types/admin';
import { easternTime, elapsed, shortDate } from './heroView.ts';
import { sentence } from './rerunView.ts';

const ZONE = 'America/New_York';
const DAY_MS = 86_400_000;
const dayOf = (at: Date) => at.toLocaleDateString('en-CA', { timeZone: ZONE });

/** "9:22 AM" today, "Tue 3:02 AM" in the days before, then "Dec 20, 3:02 AM". */
export function whenText(at: string, now = new Date()): string {
	const then = new Date(at);
	const day = dayOf(then);
	const days = Math.round((Date.parse(dayOf(now)) - Date.parse(day)) / DAY_MS);
	if (days === 0) return easternTime(then);
	if (days > 0 && days < 7) {
		return `${then.toLocaleDateString('en-US', { timeZone: ZONE, weekday: 'short' })} ${easternTime(then)}`;
	}
	return `${shortDate(day, now)}, ${easternTime(then)}`;
}

// --- history -------------------------------------------------------------------

/** What was done, as "to …" and as "You …". The date goes where the {} is, and an
 * action without a date has none. */
const DONE: Record<string, [string, string]> = {
	'publish-rerun': ['publish the re-run of {}', 'published the re-run of {}'],
	'rerun-discard': ['discard the re-run of {}', 'discarded the re-run of {}'],
	'rerun-remove': ['take the re-run of {} out of the queue', 'took the re-run of {} out of the queue'],
	'rerun-keep': [
		'keep the re-run of {} after the live report changed',
		'kept the re-run of {} after the live report changed'
	],
	'hero-undo': [
		'go back to the hero that the re-run of {} made',
		'went back to the hero that the re-run of {} made'
	],
	'publish-hero': ['publish a hero for {}', 'published a hero for {}'],
	'hero-discard': ['discard a hero draft for {}', 'discarded a hero draft for {}'],
	'hero-keep': [
		'keep a hero draft for {} after the live hero changed',
		'kept a hero draft for {} after the live hero changed'
	],
	'hero-use': ['put a hero draft into the re-run of {}', 'put a hero draft into the re-run of {}'],
	'rebuild-web': ['rebuild the site', 'rebuilt the site'],
	'git-sync': ['sync the site with main', 'synced the site with main'],
	'admin-redeploy': ['update the panel', 'updated the panel'],
	// Until December 2026 a new report or hero was a preview first.
	promote: ['publish a preview for {}', 'published a preview for {}'],
	'preview-create': ['make a preview for {}', 'made a preview for {}'],
	'preview-discard': ['discard a preview for {}', 'discarded a preview for {}'],
	'preview-promote': ['publish a preview for {}', 'published a preview for {}']
};

function words(entry: HistoryEntry): [string, string] {
	if (entry.action === 'hero-regen') {
		return {
			edit: ['edit the hero of {}', 'edited the hero of {}'],
			new: ['make a new hero for {}', 'made a new hero for {}']
		}[entry.inputs.mode as string] as [string, string] ??
			['make a hero draft for {}', 'made a hero draft for {}'];
	}
	const name = entry.action.replaceAll('-', ' ');
	return DONE[entry.action] ?? [`do “${name}” for {}`, `did “${name}” for {}`];
}

export interface HistoryLine {
	text: string;
	/** How it ended, when the sentence does not say it. */
	note: string;
	bad: boolean;
	when: string;
}

/** One entry of the history. `me` is who is signed in. */
export function historyLine(entry: HistoryEntry, me: string | null, now = new Date()): HistoryLine {
	const who = entry.principal === me ? 'You' : entry.principal;
	const date = entry.target?.match(/^\d{4}-\d{2}-\d{2}/)?.[0];
	const about = (text: string) =>
		`${who} ${date ? text.replace('{}', shortDate(date, now)) : text.replace(/ (for|of) \{\}/, '')}`;
	const when = whenText(entry.started_at, now);
	const reason = sentence(entry.reason);
	const failed = ['failed', 'refused', 'error'].includes(entry.state);
	const at = entry.finished_at ? ` at ${whenText(entry.finished_at, now)}` : '';

	if (entry.action === 'rerun') {
		// It was queued in any case. The rest is what became of it.
		const notes: Record<string, string> = {
			succeeded: `The new report was ready${at}.`,
			removed: `Taken out of the queue${at}.`,
			running: 'Not finished yet.'
		};
		const note = failed ? `It failed${at}. ${reason}`.trim() : (notes[entry.state] ?? reason);
		return { text: about('queued a re-run of {}'), note, bad: failed, when };
	}
	if (entry.action === 'pipeline-dispatch') {
		const text = failed ? 'tried to start a run for {} on GitHub' : 'started a run for {} on GitHub';
		return { text: about(text), note: failed ? `It failed. ${reason}`.trim() : '', bad: failed, when };
	}
	const [to, did] = words(entry);
	if (entry.state === 'succeeded' || entry.state === 'success') {
		return { text: about(did), note: '', bad: false, when };
	}
	if (failed) {
		return { text: about(`tried to ${to}`), note: `It failed. ${reason}`.trim(), bad: true, when };
	}
	const open = entry.state === 'running' ? 'Not finished yet.' : 'How it ended was not recorded.';
	return { text: about(`started to ${to}`), note: reason || open, bad: false, when };
}

// --- runs ----------------------------------------------------------------------

export const startedBy = (by: DayRun['by']) =>
	by ? { schedule: 'Schedule', watchdog: 'Watchdog', panel: 'You' }[by] : 'On GitHub';

export const hiddenText = (count: number) =>
	count === 0
		? ''
		: count === 1
			? '1 schedule check that ends by design is hidden.'
			: `${count} schedule checks that end by design are hidden.`;

/** What the listed runs cost. One whose cost is unknown is never counted as free. */
export function costTotal(runs: { cost_usd: number | null }[]): string {
	const known = runs.flatMap((run) => (run.cost_usd === null ? [] : [run.cost_usd]));
	if (!known.length) return '';
	const sum = `$${known.reduce((a, b) => a + b, 0).toFixed(2)}`;
	if (known.length < runs.length) return `The costs that are known add up to ${sum}.`;
	return runs.length === 1 ? `This run cost ${sum}.` : `These ${runs.length} runs cost ${sum}.`;
}

export function stepText(step: RunStep): {
	icon: 'ok' | 'failed' | 'clock' | 'spinner';
	tone: Tone;
	word: string;
	time: string;
} {
	const time = step.duration_seconds ? elapsed(step.duration_seconds) : '';
	if (step.status !== 'completed') {
		return step.status === 'in_progress'
			? { icon: 'spinner', tone: 'none', word: 'Running', time }
			: { icon: 'clock', tone: 'none', word: 'Waiting', time };
	}
	switch (step.conclusion) {
		case 'success':
			return { icon: 'ok', tone: 'ok', word: 'Done', time };
		case 'failure':
		case 'timed_out':
			return { icon: 'failed', tone: 'bad', word: 'Failed', time };
		case 'skipped':
			return { icon: 'clock', tone: 'none', word: 'Skipped', time };
		case 'cancelled':
			return { icon: 'clock', tone: 'none', word: 'Cancelled', time };
		default:
			return { icon: 'clock', tone: 'none', word: 'Not known', time };
	}
}

/** What stands in for the list of running work when it is empty. */
export function idleText(now: {
	queue: unknown[] | null | undefined;
	jobs: unknown[] | null;
	run: Pick<RunState, 'state' | 'error'> | null;
}): string {
	if (now.queue === undefined) return ''; // not answered yet
	if (now.queue === null || now.jobs === null) return 'What is running could not be read.';
	if (now.queue.length || now.jobs.length) return '';
	if (!now.run || now.run.state === 'unknown') return 'Whether the daily run is running is not known.';
	if (now.run.state === 'running' || now.run.state === 'queued') return '';
	return 'Nothing is running. The next scheduled run starts at 3:00 AM.';
}
