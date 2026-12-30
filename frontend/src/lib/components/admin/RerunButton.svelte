<!-- Asks for a re-run of one date, or leads to the one that is there already. -->
<script lang="ts">
	import Icon from '$lib/components/admin/Icon.svelte';
	import RerunDialog from '$lib/components/admin/RerunDialog.svelte';
	import { shortDate } from '$lib/services/heroView';
	import { openRerun, reviewUrl } from '$lib/services/rerunView';
	import { queue } from '$lib/stores/adminStatus';

	/** `header`: beside the title of the day itself, where the date is not repeated. */
	let {
		date,
		header = false,
		primary = false
	}: { date: string; header?: boolean; primary?: boolean } = $props();

	const there = $derived(openRerun($queue, date));
	let dialog = $state<RerunDialog>();
</script>

{#if there?.state === 'ready'}
	<a class="btn" class:pri={primary} href={reviewUrl(there)}>
		{header ? 'Review the new report' : `Review ${shortDate(date)}`}
	</a>
{:else if there}
	{#if !header}
		<a class="btn" href="/admin/days?date={date}">
			{there.state === 'waiting' ? 'In the queue' : 'See the re-run'}
		</a>
	{/if}
{:else if $queue}
	<button class="btn" class:pri={primary} onclick={() => dialog?.open()}>
		{#if header}<Icon name="refresh" />Re-run this day{:else}Re-run {shortDate(date)}{/if}
	</button>
	<RerunDialog bind:this={dialog} {date} />
{/if}
