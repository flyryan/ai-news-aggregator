/** What every admin screen shows around its own content. */
import { get, writable } from 'svelte/store';
import { getQueue, getRunningJobs } from '$lib/services/adminApi';
import { isPublishing, isRunning } from '$lib/services/rerunView';
import type { Job, Rerun } from '$lib/types/admin';

/** When the screen last heard from the service. */
export const checkedAt = writable<Date | null>(null);

/** Queued or running work, other than re-runs. Null when it could not be read. */
export const runningJobs = writable<Job[] | null>([]);

/** Every re-run that is not over. Undefined before the first answer, null when it
 * could not be read. */
export const queue = writable<Rerun[] | null | undefined>(undefined);

export const RUNNING_MS = 5_000;
const IDLE_MS = 30_000;

let timer: ReturnType<typeof setTimeout> | undefined;
let watching = false;
let reads = 0;

/** Ask now. A screen calls this right after it started something. */
export async function refreshJobs(): Promise<void> {
	clearTimeout(timer);
	const read = ++reads;
	const [jobs, reruns] = await Promise.allSettled([getRunningJobs(), getQueue()]);
	if (read !== reads) return; // something newer was asked for meanwhile
	const ofReruns = ['rerun', 'publish-rerun'];
	runningJobs.set(
		jobs.status === 'fulfilled'
			? jobs.value.jobs.filter((job) => !ofReruns.includes(job.action))
			: null
	);
	queue.set(reruns.status === 'fulfilled' ? reruns.value.queue : null);
	if (jobs.status === 'fulfilled' && reruns.status === 'fulfilled') checkedAt.set(new Date());
	const busy =
		!!get(runningJobs)?.length ||
		!!get(queue)?.some((r) => r.state === 'waiting' || isRunning(r) || isPublishing(r));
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
