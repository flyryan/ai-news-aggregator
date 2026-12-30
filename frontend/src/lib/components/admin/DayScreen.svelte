<!-- One day out of the list. -->
<script lang="ts">
	import { onMount } from 'svelte';
	import DayReport from '$lib/components/admin/DayReport.svelte';
	import Block from '$lib/components/admin/Block.svelte';
	import { AdminApiError, getDay } from '$lib/services/adminApi';
	import { Loader, keepFresh } from '$lib/services/loader.svelte';
	import type { ReportDay } from '$lib/types/admin';

	/** The parent makes a new one for another date. */
	let { date }: { date: string } = $props();

	// A date without a report is an answer, not a failure.
	const day = new Loader<{ report: ReportDay | null }>(async () => {
		try {
			return { report: await getDay(date) };
		} catch (e) {
			if (e instanceof AdminApiError && e.status === 404) return { report: null };
			throw e;
		}
	});

	onMount(() => {
		day.load();
		return keepFresh(day);
	});
</script>

<div class="screen">
	<p class="back"><a class="lnk" href="/admin/days">All days</a></p>
	<Block loader={day} what="This day">
		{#snippet children({ report })}
			{#if report}
				<DayReport day={report} links>
					{#snippet notice()}
						{#if report.invalid.length}
							<p class="bad">The report failed its check. {report.invalid.join(' ')}</p>
						{/if}
					{/snippet}
				</DayReport>
			{:else}
				<h1>No report</h1>
				<p>There is no report for {date}.</p>
			{/if}
		{/snippet}
	</Block>
</div>

<style>
	.back {
		margin-bottom: 8px;
	}
</style>
