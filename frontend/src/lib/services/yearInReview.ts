/**
 * The 2026 AI Year in Review promotion: when it shows, and what it links to.
 * It comes and goes by itself. After January 11, 2027, this file, its test,
 * YearInReview.svelte, the Navigation link and static/assets/year-in-review-2026
 * can be deleted.
 */

export const FILM_URL = 'https://2026.aatf.ai/';

/** Appears together with this edition... */
export const FIRST_EDITION = '2026-12-31';
/** ...and this is the first day without it. */
export const FIRST_DAY_WITHOUT = '2027-01-11';

/** Where each month starts in the film, in seconds (the film's own cover uses these). */
export const MONTHS: readonly { short: string; name: string; start: number }[] = [
	{ short: 'Jan', name: 'January', start: 84 },
	{ short: 'Feb', name: 'February', start: 124 },
	{ short: 'Mar', name: 'March', start: 163 },
	{ short: 'Apr', name: 'April', start: 201 },
	{ short: 'May', name: 'May', start: 270 },
	{ short: 'Jun', name: 'June', start: 406 },
	{ short: 'Jul', name: 'July', start: 530 },
	{ short: 'Aug', name: 'August', start: 612 },
	{ short: 'Sep', name: 'September', start: 705 },
	{ short: 'Oct', name: 'October', start: 905 },
	{ short: 'Nov', name: 'November', start: 1204 },
	{ short: 'Dec', name: 'December', start: 1572 }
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
