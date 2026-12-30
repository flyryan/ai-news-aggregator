/**
 * The 2026 AI Year in Review promotion: when it shows, and what it links to.
 * It comes and goes by itself. After January 11, 2027, this file, its test,
 * YearInReview.svelte, the Navigation link and year-in-review-2026 in both
 * static/assets and web/assets can be deleted. (The live server mounts web/assets
 * from git over the built copy, so the files have to be in both.)
 */

export const FILM_URL = 'https://2026.aatf.ai/';
/**
 * Starts the film by itself. Only for the "Play the film" buttons; other links
 * wait for a click. Don't put rel="noreferrer" on these links: Chrome then starts
 * the film without sound.
 */
export const PLAY_URL = `${FILM_URL}#play`;

/** Appears together with this edition... */
export const FIRST_EDITION = '2026-12-31';
/** ...and this is the first day without it. */
export const FIRST_DAY_WITHOUT = '2027-01-11';

/**
 * Where to open the film for each month, in seconds: on the month's first story.
 * That is up to 5 seconds after the month begins, because a link opens on a still
 * picture and the exact start often still shows the month before.
 */
export const MONTHS: readonly { short: string; name: string; start: number }[] = [
	{ short: 'Jan', name: 'January', start: 84 },
	{ short: 'Feb', name: 'February', start: 125 },
	{ short: 'Mar', name: 'March', start: 165 },
	{ short: 'Apr', name: 'April', start: 206 },
	{ short: 'May', name: 'May', start: 272 },
	{ short: 'Jun', name: 'June', start: 408 },
	{ short: 'Jul', name: 'July', start: 531 },
	{ short: 'Aug', name: 'August', start: 613 },
	{ short: 'Sep', name: 'September', start: 706 },
	{ short: 'Oct', name: 'October', start: 907 },
	{ short: 'Nov', name: 'November', start: 1206 },
	{ short: 'Dec', name: 'December', start: 1573 }
];

/** Today's date in US Eastern time, as YYYY-MM-DD: the site's editions are dated in it. */
export function easternDate(now: Date): string {
	const parts = new Intl.DateTimeFormat('en-US', {
		timeZone: 'America/New_York',
		year: 'numeric',
		month: '2-digit',
		day: '2-digit'
	}).formatToParts(now);
	const part = (type: string) => parts.find((p) => p.type === type)?.value ?? '';
	return `${part('year')}-${part('month')}-${part('day')}`;
}

/**
 * Starts with the edition, not the clock, so it never shows before the
 * December 31 report is out. Ends on the date, so a late or missing January 11
 * edition cannot keep it up.
 */
export function promotionIsOn(latestEdition: string | undefined, now: Date): boolean {
	if (!latestEdition || latestEdition < FIRST_EDITION) return false;
	return easternDate(now) < FIRST_DAY_WITHOUT;
}

/** Where the film's ending begins, in seconds: the right-hand end of December. */
const ENDING = 1941;

/** Where this visitor is in the film. `null` for someone who hasn't started. */
export type Place = { done: true } | { done: false; seconds: number; month: number } | null;

/**
 * Reads the place the film's page saves in a cookie shared across aatf.ai:
 * `yir2026=<seconds>.<film length>.<month 1-12>`, or `yir2026=done` from the
 * ending on. This site only reads it. Anything unexpected counts as not started.
 */
export function savedPlace(cookies: string): Place {
	const value = cookies.match(/(?:^|;\s*)yir2026=([^;]*)/)?.[1];
	if (value === 'done') return { done: true };
	const [, seconds, length, month] = (value?.match(/^(\d{1,5})\.(\d{1,5})\.(\d{1,2})$/) ?? []).map(Number);
	if (!(seconds <= length && month >= 1 && month <= 12)) return null;
	return { done: false, seconds, month };
}

/** 1213 is "20:13". */
export function clock(seconds: number): string {
	return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

/** How much of a month (1-12) the visitor has watched, from 0 to 1. */
export function watched(month: number, place: Place): number {
	if (!place) return 0;
	if (place.done || month < place.month) return 1;
	if (month > place.month) return 0;
	const start = MONTHS[month - 1].start;
	const end = MONTHS[month]?.start ?? ENDING;
	return Math.min(1, Math.max(0, (place.seconds - start) / (end - start)));
}
