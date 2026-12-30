/** The words and colours of Today, Days and Sources, apart from their markup. */
import type {
	DayRow,
	ReportDay,
	RunState,
	SourceCell,
	SourceGrid,
	Tone
} from '$lib/types/admin';
import { easternTime, shortDate } from './heroView.ts';

export interface StateText {
	text: string;
	tone: Tone;
	icon: 'ok' | 'failed' | 'alert' | 'clock' | 'spinner';
}

const RUN_HOUR = 3; // Eastern
const ZONE = 'America/New_York';

// --- dates ----------------------------------------------------------------

/** A report date is a day, not a moment, so no time zone may shift it. */
const weekday = (date: string, length: 'long' | 'short') =>
	new Date(`${date}T12:00:00Z`).toLocaleDateString('en-US', { timeZone: 'UTC', weekday: length });

function monthDay(date: string, now: Date): string {
	const sameYear = date.slice(0, 4) === now.toLocaleDateString('en-CA', { timeZone: ZONE }).slice(0, 4);
	return new Date(`${date}T12:00:00Z`).toLocaleDateString('en-US', {
		timeZone: 'UTC',
		month: 'long',
		day: 'numeric',
		...(sameYear ? {} : { year: 'numeric' })
	});
}

/** "Wednesday, December 30" */
export const dayTitle = (date: string, now = new Date()) =>
	`${weekday(date, 'long')}, ${monthDay(date, now)}`;
/** "Wed, December 30" */
export const phoneTitle = (date: string, now = new Date()) =>
	`${weekday(date, 'short')}, ${monthDay(date, now)}`;
/** "Wed, Dec 30" */
export const rowDate = (date: string, now = new Date()) =>
	`${weekday(date, 'short')}, ${shortDate(date, now)}`;
/** "Wed 30" */
export const recentDate = (date: string) => `${weekday(date, 'short')} ${Number(date.slice(8))}`;

// --- one report -------------------------------------------------------------

export function headline(day: { level: DayRow['level'] }): StateText {
	if (day.level === 'good') return { text: 'Live', tone: 'ok', icon: 'ok' };
	return day.level === 'warn'
		? { text: 'Live, with problems', tone: 'low', icon: 'alert' }
		: { text: 'Live, with problems', tone: 'bad', icon: 'failed' };
}

export const costText = (cost: number | null) => (cost === null ? 'Unknown' : `$${cost.toFixed(2)}`);

export function publishedText(day: ReportDay, now = new Date()): string {
	let when = 'Publish time unknown';
	if (day.published_at) {
		const on = new Date(day.published_at).toLocaleDateString('en-CA', { timeZone: ZONE });
		when = `Published ${on === day.date ? '' : `${shortDate(on, now)} at `}${easternTime(day.published_at)}`;
	}
	const items = day.items === null ? 'item count unknown' : `${day.items.toLocaleString('en-US')} items`;
	const cost = day.cost_usd === null ? 'cost unknown' : costText(day.cost_usd);
	return `${when}, ${items}, ${cost}`;
}

/** What is going on with today's report. Null once it is up and nothing runs. */
export function todayNotice(
	today: string,
	day: ReportDay | null,
	run: RunState | null,
	now = new Date()
): StateText | null {
	const other = run?.report_date && run.report_date !== today ? run.report_date : null;
	const forDate = other ? ` for ${shortDate(other, now)}` : '';
	if (run?.state === 'queued') {
		return { text: `A run${forDate} is waiting to start`, tone: 'none', icon: 'clock' };
	}
	if (run?.state === 'running') {
		const minutes = (seconds: number) => `${Math.max(1, Math.round(seconds / 60))} min`;
		let text = `Running now${forDate}`;
		if (run.step) text += `: ${run.step}`;
		if (run.started_at) {
			text += `, ${minutes((now.getTime() - new Date(run.started_at).getTime()) / 1000)} so far`;
		}
		if (run.typical_seconds) text += `. Recent runs took about ${minutes(run.typical_seconds)}`;
		return { text, tone: 'none', icon: 'spinner' };
	}
	if (day && day.date >= today) return null;
	const hour = Number(
		now.toLocaleTimeString('en-US', { timeZone: ZONE, hour: 'numeric', hourCycle: 'h23' })
	);
	if (hour < RUN_HOUR) {
		return { text: "Today's run starts at 3:00 AM", tone: 'none', icon: 'clock' };
	}
	if (run?.state === 'failed') {
		return {
			text: "Today's report is not published. The newest run failed",
			tone: 'bad',
			icon: 'failed'
		};
	}
	const unread =
		run?.state === 'unknown' ? '. GitHub could not be read, so a run may be working on it' : '';
	return { text: `Today's report is not published yet${unread}`, tone: 'low', icon: 'alert' };
}

/** "Nothing needs attention", or what that could not be said about. */
export function allClear(unchecked: string[], more: string[]): { clear: boolean; text: string } {
	const all = [...more, ...unchecked];
	if (!all.length) return { clear: true, text: 'Nothing needs attention' };
	const list = all.length === 1 ? all[0] : `${all.slice(0, -1).join(', ')} and ${all.at(-1)}`;
	return { clear: false, text: `Nothing found, but ${list} could not be checked` };
}

// --- the list of days ---------------------------------------------------------

const missing = (row: DayRow): StateText =>
	row.state === 'pending'
		? { text: 'Not published yet', tone: 'none', icon: 'clock' }
		: { text: 'No report', tone: 'bad', icon: 'failed' };

export function rowState(row: DayRow): StateText {
	if (row.state !== 'live') return missing(row);
	return { ...headline(row), text: ['Live', ...row.problems].join('. ') };
}

/** The same in one or two words, beside a small picture. */
export function recentState(row: DayRow): StateText {
	if (row.state !== 'live') return missing(row);
	return { ...headline(row), text: row.level === 'good' ? 'Good' : row.problems[0] };
}

// --- the grid of sources --------------------------------------------------------

export function shortCount(count: number): string {
	if (count < 1000) return String(count);
	return `${count < 10_000 ? (count / 1000).toFixed(1) : Math.round(count / 1000)}k`;
}

export interface CellLook {
	kind: 'fine' | 'plain' | 'failed' | 'low' | 'cut' | 'unknown' | 'none';
	/** How green a "fine" cell is: from 0.1 for nothing to 0.42 for the usual count. */
	shade: number;
}

export function cellLook(cell: SourceCell | null): CellLook {
	if (!cell) return { kind: 'none', shade: 0 };
	if (cell.status === 'cut_short') return { kind: 'cut', shade: 0 };
	if (cell.status !== 'ok' && cell.status !== 'expected') return { kind: cell.status, shade: 0 };
	// Without a usual count there is nothing to be above or below.
	if (cell.usual === null || cell.count === null) return { kind: 'plain', shade: 0 };
	const share = cell.usual === 0 ? 1 : Math.min(1, cell.count / cell.usual);
	return { kind: 'fine', shade: Number((0.1 + 0.32 * share).toFixed(2)) };
}

export function cellTitle(
	label: string,
	date: string,
	cell: SourceCell | null,
	now = new Date()
): string {
	const where = `${label}, ${rowDate(date, now)}: `;
	if (!cell) return `${where}no report`;
	const count = cell.count?.toLocaleString('en-US');
	const usual = cell.usual?.toLocaleString('en-US');
	switch (cell.status) {
		case 'failed':
			return `${where}${count ? `${count}, ` : ''}failed`;
		case 'low':
			return `${where}${count}, far below the usual ${usual}`;
		case 'cut_short':
			return `${where}${count}, cut short`;
		case 'unknown':
			return `${where}unknown`;
		case 'expected':
			return `${where}${count}, an expected gap`;
		default:
			return `${where}${count}${usual ? `, usual ${usual}` : ''}`;
	}
}

/** Which day to explain before one is chosen. */
export function newestProblem(grid: SourceGrid): { source: string; date: string } | null {
	for (let i = grid.dates.length - 1; i >= 0; i--) {
		const source = grid.sources.find((s) => {
			const cell = s.cells[i];
			return cell && cell.status !== 'ok' && cell.status !== 'expected';
		});
		if (source) return { source: source.name, date: grid.dates[i] };
	}
	return null;
}
