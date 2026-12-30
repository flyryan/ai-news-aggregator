/** What every admin screen shows around its own content. */
import { writable } from 'svelte/store';
import { getRunningJobs } from '$lib/services/adminApi';
import type { Job } from '$lib/types/admin';

/** When the screen last heard from the service. */
export const checkedAt = writable<Date | null>(null);

/** Queued or running work. Null when it could not be read. */
export const runningJobs = writable<Job[] | null>([]);

const RUNNING_MS = 5_000;
const IDLE_MS = 30_000;

let timer: ReturnType<typeof setTimeout> | undefined;
let watching = false;

/** Ask now. A screen calls this right after it started something. */
export async function refreshJobs(): Promise<void> {
	clearTimeout(timer);
	let busy = false;
	try {
		const { jobs } = await getRunningJobs();
		runningJobs.set(jobs);
		checkedAt.set(new Date());
		busy = jobs.length > 0;
	} catch {
		runningJobs.set(null);
	}
	clearTimeout(timer);
	if (watching) timer = setTimeout(refreshJobs, busy ? RUNNING_MS : IDLE_MS);
}

export function watchJobs(): () => void {
	watching = true;
	refreshJobs();
	return () => {
		watching = false;
		clearTimeout(timer);
	};
}
