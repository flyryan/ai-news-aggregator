/** The words and choices of re-runs and their review, apart from the markup. */
import type { ActivityRun, DayRun, Rerun, RerunOffer, Review, Tone } from '$lib/types/admin';
import { easternTime, shortDate, type Step } from './heroView.ts';

const ON_GITHUB = ['starting', 'running', 'fetching'];
const PUBLISHING = ['saving', 'deploying', 'unknown'];

/** From the start of the run until its report can be reviewed. */
export const isRunning = (rerun: Rerun) => ON_GITHUB.includes(rerun.state);
export const isPublishing = (rerun: Rerun) => PUBLISHING.includes(rerun.state);
/** Ended without a report that could be reviewed. */
export const endedBadly = (rerun: Rerun) =>
	['failed', 'invalid', 'expired', 'replaced'].includes(rerun.state);

/** The entry that keeps this date from being asked for again. */
export const openRerun = (queue: Rerun[] | null | undefined, date: string): Rerun | undefined =>
	queue?.find((rerun) => rerun.date === date && !endedBadly(rerun));

const minutes = (seconds: number) => Math.max(1, Math.round(seconds / 60));
const since = (at: string, now: Date) => minutes((now.getTime() - new Date(at).getTime()) / 1000);
const count = (n: number) => n.toLocaleString('en-US');
const many = (n: number, one: string) => `${count(n)} ${one}${n === 1 ? '' : 's'}`;
const list = (names: string[]) =>
	names.length < 2 ? (names[0] ?? '') : `${names.slice(0, -1).join(', ')} and ${names.at(-1)}`;
export const sentence = (text: string | null) => (text ? text.replace(/([^.!?])$/, '$1.') : '');

// --- the strip and the queue -------------------------------------------------

/** GitHub sees the pipeline as one step, so this is as precise as it gets. */
export function phaseText(rerun: Rerun): string {
	if (rerun.state === 'starting') return 'Asking GitHub for the run';
	if (rerun.state === 'fetching') return 'Fetching the new report';
	if (rerun.on_github !== 'in_progress') return 'Waiting for GitHub to start it';
	return rerun.phase === 'working'
		? 'Collecting and analyzing'
		: rerun.phase === 'finishing'
			? 'Checking the new report'
			: 'Preparing';
}

export interface StripEntry {
	key: string;
	icon: 'spinner' | 'clock' | 'eye' | 'failed';
	title: string;
	text: string;
	href: string;
	link: string;
}

export const reviewUrl = (rerun: Pick<Rerun, 'id'>) => `/admin/review?id=${rerun.id}`;

/** What the strip under the header says about the queue, on every screen. */
export function strip(queue: Rerun[], now = new Date()): StripEntry[] {
	const entries: StripEntry[] = [];
	const waiting = queue.filter((rerun) => rerun.state === 'waiting');
	const next = waiting.length ? ` Next: ${waiting.map((r) => shortDate(r.date, now)).join(', ')}.` : '';
	const running = queue.find(isRunning);
	for (const rerun of queue) {
		const date = shortDate(rerun.date, now);
		const day = `/admin/days?date=${rerun.date}`;
		const key = `${rerun.id} ${rerun.state}`;
		if (rerun === running) {
			const soFar = rerun.began ? `, ${many(since(rerun.began, now), 'minute')} so far` : '';
			entries.push({
				key, icon: 'spinner', title: `Re-running ${date}.`, href: day, link: 'See the queue',
				text: `${phaseText(rerun)}${soFar}.${rerun.reason ? ` ${sentence(rerun.reason)}` : ''}${next}`
			});
		} else if (rerun === waiting[0] && !running) {
			const more = waiting.length > 1 ? ` After it: ${waiting.slice(1).map((r) => shortDate(r.date, now)).join(', ')}.` : '';
			entries.push({
				key, icon: 'clock', title: `The re-run of ${date} is waiting.`, href: day,
				link: 'See the queue', text: `${sentence(rerun.reason) || 'It starts in a moment.'}${more}`
			});
		} else if (rerun.state === 'ready') {
			entries.push({
				key, icon: 'eye', title: `${date} is ready for your review.`,
				text: 'Nothing has been published.', href: reviewUrl(rerun), link: 'Review'
			});
		} else if (isPublishing(rerun)) {
			entries.push({
				key, icon: 'spinner', title: `Publishing the new ${date}.`,
				text: rerun.state === 'deploying' ? 'Until the public site shows it.' : sentence(rerun.reason),
				href: reviewUrl(rerun), link: 'Show'
			});
		} else if (endedBadly(rerun)) {
			entries.push({
				key, icon: 'failed', title: `${endText(rerun, date)}.`, text: '', href: day, link: 'See why'
			});
		}
	}
	return entries;
}

/** "The re-run of Dec 29 failed" */
export function endText(rerun: Rerun, date: string): string {
	if (rerun.state === 'invalid') return `The new report for ${date} failed its check`;
	if (rerun.state === 'expired') return `The new report for ${date} was not reviewed in time`;
	if (rerun.state === 'replaced') return `The new report for ${date} was replaced`;
	return `The re-run of ${date} failed`;
}

/** The line below a date in the queue. */
export function queueState(rerun: Rerun): string {
	if (rerun.state === 'waiting') return rerun.reason ?? 'It starts in a moment.';
	if (isRunning(rerun)) return phaseText(rerun);
	if (rerun.state === 'ready') return 'Ready for your review';
	if (isPublishing(rerun)) return 'Being published';
	return { invalid: 'Failed its check', expired: 'Not reviewed in time', replaced: 'Replaced' }[
		rerun.state as string
	] ?? 'Failed';
}

/** Whether the queue can still let go of it. */
export const removable = (rerun: Rerun) =>
	rerun.state === 'waiting' ||
	rerun.state === 'fetching' ||
	(rerun.state === 'starting' && !!rerun.reason);

// --- the dialog ------------------------------------------------------------------

const money = (n: number) => `$${n.toFixed(2)}`;
const amount = (text: string) => text.replace(/ credits?$/, '');

export function costLine(costs: RerunOffer['costs']): string {
	if (!costs) return 'What recent runs cost is not known.';
	const [low, high] = [money(costs.low), money(costs.high)];
	const range = low === high ? low : `${low} to ${high}`;
	if (!costs.newest) return `Recent runs cost ${range}.`;
	return costs.runs === 1 ? `The last run cost ${range}.` : `The last ${costs.runs} runs cost ${range}.`;
}

export function redditLine({ daily, left }: RerunOffer['reddit']): string {
	if (daily && left) return `Reddit uses about ${amount(daily)} of your ${amount(left)} credits.`;
	if (daily) return `Reddit uses about ${amount(daily)} credits. How many are left is not known.`;
	if (left) return `Reddit uses some of your ${amount(left)} credits.`;
	return 'Reddit uses credits. How many are left is not known.';
}

/** Reddit is read from the newest post back, and only so far. The gatherer warns
 * about the same thing in its log. */
export function thinRedditLine(date: string, now = new Date()): string | null {
	const today = now.toLocaleDateString('en-CA', { timeZone: 'America/New_York' });
	return (Date.parse(today) - Date.parse(date)) / 86_400_000 > 2
		? 'This date is more than two days old, so Reddit may come back with fewer posts than usual.'
		: null;
}

/** What is ahead of it, or null when it starts right away. */
export function waitLine(offer: RerunOffer): string | null {
	if (offer.ahead.length) return `It starts after ${list(offer.ahead)}.`;
	if (offer.hold) return sentence(offer.hold);
	return offer.error ? 'It starts once GitHub can be read again.' : null;
}

// --- progress ----------------------------------------------------------------------

export function rerunSteps(
	rerun: Rerun,
	usual: [number, number] | null,
	now = new Date()
): Step[] {
	const working = rerun.phase === 'working' || rerun.phase === 'finishing' || rerun.state === 'fetching';
	const at = rerun.state === 'waiting' ? 0 : rerun.state === 'ready' ? 3 : working ? 2 : 1;
	const soFar = rerun.began ? `${since(rerun.began, now)} min so far.` : '';
	const [low, high] = usual?.map(minutes) ?? [];
	const take = !usual ? '' : low === high ? ` Runs take about ${low}.` : ` Runs take ${low} to ${high}.`;
	const trouble = rerun.reason ? ` ${sentence(rerun.reason)}` : '';
	const notes = [
		at === 0 ? rerun.reason || 'It starts in a moment.' : easternTime(rerun.asked_at),
		at === 1 ? `${phaseText(rerun)}.${trouble}` : at > 1 ? 'Done' : 'On GitHub',
		at === 2
			? `${rerun.state === 'running' && rerun.phase === 'working' ? '' : `${phaseText(rerun)}. `}${soFar}${take}${trouble}`
			: at > 2 && rerun.seconds !== null
				? `Took ${minutes(rerun.seconds)} min`
				: 'All sources, and a new hero',
		'Nothing is published yet',
		'After you publish'
	];
	return ['Queued', 'Starting', 'Running', 'Your review', 'Live'].map(
		(name, i) => ({ name, note: notes[i], state: i < at ? 'done' : i === at ? 'now' : 'next' })
	);
}

export function publishRerunSteps(rerun: Rerun): Step[] {
	const at = { saving: 0, unknown: 0, deploying: 1, live: 3 }[rerun.state as string] ?? 0;
	return [
		{ name: 'Saving', note: 'A signed commit with the new report' },
		{ name: 'Deploying', note: 'Until the public site shows the new report' },
		{ name: 'Live', note: 'Readers see it' }
	].map((step, i) => ({ ...step, state: i < at ? 'done' : i === at ? 'now' : 'next' }));
}

// --- the runs of a date ---------------------------------------------------------------

export const runBy = (run: Pick<DayRun, 'by'>) =>
	run.by
		? { schedule: 'Schedule', watchdog: 'Watchdog', panel: 'You, from the panel' }[run.by]
		: 'On GitHub, by hand';

export function runResult(run: Pick<ActivityRun, 'result' | 'missing'>): {
	text: string;
	tone: Tone;
	icon: 'ok' | 'failed' | 'alert' | 'clock' | 'spinner' | 'eye';
} {
	const plain = (text: string) => ({ text, tone: 'none' as const, icon: 'clock' as const });
	switch (run.result) {
		case 'running':
		case 'starting':
		case 'fetching':
			return { text: 'Running', tone: 'none', icon: 'spinner' };
		case 'queued':
			return plain('Waiting for GitHub to start it');
		case 'published': {
			if (!run.missing) return { text: 'Published. Its sources are not known', tone: 'none', icon: 'alert' };
			const { without, little } = run.missing;
			const gaps = [
				without.length ? `without ${list(without)}` : '',
				little.length ? `with little from ${list(little)}` : ''
			].filter(Boolean);
			return gaps.length
				? { text: `Published ${gaps.join(', ')}`, tone: 'bad', icon: 'failed' }
				: { text: 'Published', tone: 'ok', icon: 'ok' };
		}
		case 'live':
			return { text: 'Published', tone: 'ok', icon: 'ok' };
		case 'ready':
			return { text: 'Ready for your review', tone: 'none', icon: 'eye' };
		case 'publishing':
			return { text: 'Being published', tone: 'none', icon: 'spinner' };
		case 'invalid':
			return { text: 'Failed its check', tone: 'bad', icon: 'failed' };
		case 'failed':
			return { text: 'Failed', tone: 'bad', icon: 'failed' };
		case 'cancelled':
			return plain('Cancelled');
		case 'discarded':
			return plain('Discarded');
		case 'expired':
			return plain('Not reviewed in time');
		case 'replaced':
			return plain('Replaced');
		case 'unpublished':
			return plain('Not published');
		default:
			return plain('Not known');
	}
}

export const minutesText = (seconds: number | null) =>
	seconds === null ? '' : `${minutes(seconds)} min`;

// --- the review ---------------------------------------------------------------------------

/** "Finished 9:37 AM, took 15 minutes, cost $1.25." */
export function finishedText(rerun: Rerun): string {
	const parts = [
		rerun.ended ? `Finished ${easternTime(rerun.ended)}` : 'Finished',
		rerun.seconds === null ? '' : `took ${many(minutes(rerun.seconds), 'minute')}`,
		rerun.cost_usd === null ? 'cost unknown' : `cost ${money(rerun.cost_usd)}`
	];
	return `${parts.filter(Boolean).join(', ')}.`;
}

type Source = NonNullable<Review['report']>['sources'][number];
const wrong = (status?: string) => status === 'failed' || status === 'low';

/** How the new count differs, and whether that matters. */
export function change(source: Source): { text: string; tone: Tone } {
	const [before, after] = [source.live?.count ?? null, source.new.count];
	const tone = wrong(source.new.status) ? 'bad' : wrong(source.live?.status) ? 'ok' : 'none';
	if (before === null || after === null) return { text: '', tone };
	const by = after - before;
	return { text: by > 0 ? `+${count(by)}` : by < 0 ? `-${count(-by)}` : '0', tone };
}

/** What is wrong with the new report, by source. */
export const newProblems = (report: NonNullable<Review['report']>) =>
	report.sources
		.filter((source) => !['ok', 'expected'].includes(source.new.status))
		.map((source) => ({ label: source.label, text: source.new.reasons.join(' ') }));
