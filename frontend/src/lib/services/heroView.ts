/** The words and choices of the Hero screen, apart from its markup. */
import type { HeroDraft, HeroOrigin, HeroPage, HeroPublish, Job } from '$lib/types/admin';

const ZONE = 'America/New_York';

const easternDay = (at: Date) => at.toLocaleDateString('en-CA', { timeZone: ZONE });

/** "8:58 AM", Eastern. */
export function easternTime(at: string | Date): string {
	return new Date(at)
		.toLocaleTimeString('en-US', { timeZone: ZONE, hour: 'numeric', minute: '2-digit' })
		.replace(/\s/g, ' ');
}

/** A report date is a day, not a moment, so no time zone may shift it. */
function dayText(date: string, month: 'long' | 'short', now: Date): string {
	const sameYear = date.slice(0, 4) === easternDay(now).slice(0, 4);
	return new Date(`${date}T12:00:00Z`).toLocaleDateString('en-US', {
		timeZone: 'UTC',
		month,
		day: 'numeric',
		...(sameYear ? {} : { year: 'numeric' })
	});
}

/** "December 30" */
export const longDate = (date: string, now = new Date()) => dayText(date, 'long', now);
/** "Dec 30" */
export const shortDate = (date: string, now = new Date()) => dayText(date, 'short', now);

/** "1:24" */
export function elapsed(seconds: number): string {
	const two = (n: number) => String(n).padStart(2, '0');
	const hours = Math.floor(seconds / 3600);
	const minutes = Math.floor((seconds % 3600) / 60);
	return hours
		? `${hours}:${two(minutes)}:${two(seconds % 60)}`
		: `${minutes}:${two(seconds % 60)}`;
}

/** "Draft 1 changed 5% of the image" */
export function changedText(draft: HeroDraft): string {
	const name = `Draft ${draft.number}`;
	if (draft.changed === null) return `${name} is a new image`;
	const percent = Math.round(draft.changed * 100);
	const from =
		draft.start?.kind === 'draft'
			? `Draft ${draft.start.number}`
			: draft.start?.kind === 'version'
				? 'the earlier version'
				: 'the image';
	return `${name} changed ${percent < 1 ? 'less than 1' : percent}% of ${from}`;
}

/** Who published a hero, and when. */
export function originText(hero: HeroOrigin, date: string): string {
	if (hero.made_by === 'rerun') return "The new report's hero as it is now";
	if (!hero.made_at || hero.made_by === 'unknown') return 'Its history could not be read';
	const day = easternDay(new Date(hero.made_at));
	const time = easternTime(hero.made_at);
	const on = day === date ? '' : `on ${shortDate(day)} `;
	if (hero.made_by === 'pipeline') return `Made with the report, published ${on && `${on}at `}${time}`;
	if (hero.made_by === 'panel') return `Published from this panel ${on}at ${time}`;
	return `${on ? `${shortDate(day)}, ` : ''}${time}. ${hero.subject}`;
}

/** The draft next to the live hero: the chosen one, or the newest not yet live. */
export function draftToShow(page: HeroPage, chosen?: number | null): HeroDraft | undefined {
	return page.drafts.find((d) => d.number === chosen) ?? page.drafts.find((d) => !d.is_live);
}

export interface Step {
	name: string;
	note: string;
	state: 'done' | 'now' | 'next';
}

export function publishSteps(publish: HeroPublish): Step[] {
	const now = { saving: 0, deploying: 1, live: 3 }[publish.state as string] ?? 0;
	return [
		{ name: 'Saving', note: 'A signed commit with the new picture' },
		{ name: 'Deploying', note: 'Until the public site shows the new picture' },
		{ name: 'Live', note: 'Readers see it' }
	].map((step, i) => ({ ...step, state: i < now ? 'done' : i === now ? 'now' : 'next' }));
}

const JOBS: Record<string, string> = {
	'hero-regen': 'Making a hero draft',
	'publish-hero': 'Publishing the hero',
	'rebuild-web': 'Rebuilding the site',
	'git-sync': 'Syncing the site with main',
	'admin-redeploy': 'Updating the panel'
};

/** One entry of the strip under the header. */
export function jobText(job: Job, now = new Date()): { text: string; href: string | null } {
	const text = JOBS[job.action] ?? job.action;
	const date = job.target?.match(/^\d{4}-\d{2}-\d{2}/)?.[0];
	if (!date) return { text, href: text === job.action ? null : '/admin/system' };
	const review = job.inputs?.review ? `&review=${job.inputs.review}` : '';
	return {
		text: `${text} for ${review ? 'the new ' : ''}${shortDate(date, now)}`,
		href: `/admin/hero?date=${date}${review}`
	};
}
