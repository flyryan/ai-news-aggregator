<!-- Every re-run that is not over, and what can still be done about it. -->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import { removeRerun } from '$lib/services/adminApi';
	import { shortDate } from '$lib/services/heroView';
	import { endedBadly, queueState, removable, reviewUrl } from '$lib/services/rerunView';
	import { queue, refreshJobs } from '$lib/stores/adminStatus';
	import type { Rerun } from '$lib/types/admin';

	/** `children` is other work, or that there is none. Without it an empty queue
	 * is not shown at all. */
	let { title = 'Queue', children }: { title?: string; children?: Snippet } = $props();

	let busy = $state(false);
	let problem = $state<string | null>(null);

	async function remove(rerun: Rerun) {
		busy = true;
		problem = null;
		try {
			await removeRerun(rerun.id);
		} catch (e) {
			problem = e instanceof Error ? e.message : 'It could not be removed.';
		}
		await refreshJobs();
		busy = false;
	}
</script>

{#if $queue?.length || problem || children}
	<section id="queue">
		<h2>{title}</h2>
		{#if problem}<p class="bad" role="alert">{problem}</p>{/if}
		{@render children?.()}
		{#each $queue ?? [] as rerun (rerun.id)}
			<div class="it row sp">
				<span>
					<a href="/admin/days?date={rerun.date}"><b>{shortDate(rerun.date)}</b></a><br />
					<small class:bad={endedBadly(rerun)}>{queueState(rerun)}</small>
				</span>
				<span class="row">
					{#if rerun.state === 'ready'}
						<a class="btn" href={reviewUrl(rerun)}>Review</a>
					{:else if rerun.html_url}
						<a class="lnk" href={rerun.html_url} target="_blank" rel="noopener">Open in GitHub</a>
					{/if}
					{#if removable(rerun) || endedBadly(rerun)}
						<button
							class="btn"
							disabled={busy}
							aria-label="{endedBadly(rerun) ? 'Dismiss' : 'Remove'} {shortDate(rerun.date)}"
							onclick={() => remove(rerun)}>{endedBadly(rerun) ? 'Dismiss' : 'Remove'}</button
						>
					{/if}
				</span>
			</div>
		{/each}
	</section>
{/if}

<style>
	h2 {
		margin-bottom: 8px;
	}
	.it {
		padding: 12px 0;
		border-top: 1px solid var(--ln2);
	}
	/* After .screen small, which is grey. */
	small.bad {
		color: var(--red);
	}
</style>
