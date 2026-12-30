<!-- How the re-run of a day is going, or why it ended without a new report. -->
<script lang="ts">
	import Icon from '$lib/components/admin/Icon.svelte';
	import Steps from '$lib/components/admin/Steps.svelte';
	import { removeRerun } from '$lib/services/adminApi';
	import { longDate } from '$lib/services/heroView';
	import { endedBadly, endText, isPublishing, rerunSteps, reviewUrl, sentence } from '$lib/services/rerunView';
	import { refreshJobs } from '$lib/stores/adminStatus';
	import type { Rerun } from '$lib/types/admin';

	let { rerun, usual }: { rerun: Rerun; usual: [number, number] | null } = $props();
	let problem = $state<string | null>(null);

	async function dismiss() {
		try {
			await removeRerun(rerun.id);
			await refreshJobs();
		} catch (e) {
			problem = e instanceof Error ? e.message : 'It could not be dismissed.';
		}
	}
</script>

{#if endedBadly(rerun)}
	<div class="note red" role="alert">
		<Icon name="failed" />
		<span>
			<b>{endText(rerun, longDate(rerun.date))}.</b>
			{sentence(rerun.reason)} Nothing was published. {problem ?? ''}
		</span>
		<span class="row">
			{#if rerun.html_url}
				<a class="btn" href={rerun.html_url} target="_blank" rel="noopener">
					Open in GitHub <Icon name="external" size={14} />
				</a>
			{/if}
			<button class="btn" onclick={dismiss}>Dismiss</button>
		</span>
	</div>
{:else if isPublishing(rerun)}
	<p class="note" role="status">
		<Icon name="spinner" />
		<span>The new report is being published. <a class="lnk" href={reviewUrl(rerun)}>Show</a></span>
	</p>
{:else}
	<Steps label="Re-run of {longDate(rerun.date)}" steps={rerunSteps(rerun, usual)} />
{/if}

<style>
	.note {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 10px;
		margin-top: 14px;
		padding: 10px 14px;
		border-radius: 10px;
		background: var(--btn);
		overflow-wrap: anywhere;
	}
	.note > span:first-of-type {
		flex: 1 1 220px;
	}
	.red {
		background: var(--redt);
	}
	.red > :global(svg) {
		color: var(--red);
	}
</style>
