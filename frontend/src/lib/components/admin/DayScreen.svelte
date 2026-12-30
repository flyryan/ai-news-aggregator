<script lang="ts">
	import { onMount } from 'svelte';
	import Block from '$lib/components/admin/Block.svelte';
	import DayReport from '$lib/components/admin/DayReport.svelte';
	import DayRunsTable from '$lib/components/admin/DayRuns.svelte';
	import QueueList from '$lib/components/admin/QueueList.svelte';
	import RecentDays from '$lib/components/admin/RecentDays.svelte';
	import RerunButton from '$lib/components/admin/RerunButton.svelte';
	import RerunNotice from '$lib/components/admin/RerunNotice.svelte';
	import { AdminApiError, getDay, getDayRuns, getDays } from '$lib/services/adminApi';
	import { Loader, keepFresh } from '$lib/services/loader.svelte';
	import { dayTitle } from '$lib/services/reportView';
	import { queue } from '$lib/stores/adminStatus';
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
	const runs = new Loader(() => getDayRuns(date));
	const days = new Loader(() => getDays(false));

	/** Its newest re-run that is not over. */
	const rerun = $derived($queue?.findLast((entry) => entry.date === date));
	const past = $derived(date <= new Date().toLocaleDateString('en-CA', { timeZone: 'America/New_York' }));

	let seen: string | undefined;
	$effect(() => {
		// A re-run went on, so its row in the table did too.
		const now = $queue ? `${rerun?.id} ${rerun?.state}` : undefined;
		if (seen !== undefined && now !== undefined && now !== seen) {
			runs.load();
			day.load();
		}
		seen = now ?? seen;
	});

	onMount(() => {
		day.load();
		runs.load();
		days.load();
		return keepFresh(day, runs, days);
	});
</script>

{#snippet progress()}
	{#if rerun}<RerunNotice {rerun} usual={runs.data?.usual_seconds ?? null} />{/if}
{/snippet}

<div class="screen two">
	<div class="report">
		<Block loader={day} what="This day">
			{#snippet children({ report })}
				{#if report}
					<DayReport day={report} links {progress}>
						{#snippet notice()}
							{#if report.invalid.length}
								<p class="bad">The report failed its check. {report.invalid.join(' ')}</p>
							{/if}
						{/snippet}
						{#snippet actions()}
							<RerunButton {date} header primary={report.level !== 'good'} />
						{/snippet}
					</DayReport>
				{:else}
					<div class="row sp wrap">
						<h1>{dayTitle(date)}</h1>
						{#if past}<RerunButton {date} header primary />{/if}
					</div>
					<p>There is no report for this date.</p>
					{@render progress()}
				{/if}
			{/snippet}
		</Block>
		<Block loader={runs} what="The runs for this date">
			{#snippet children(data)}<DayRunsTable runs={data} />{/snippet}
		</Block>
	</div>

	<aside>
		<QueueList />
		<section>
			<h2>Recent days</h2>
			<Block loader={days} what="Recent days">
				{#snippet children(data)}<RecentDays days={data.days.slice(0, 8)} />{/snippet}
			</Block>
		</section>
	</aside>
</div>

<style>
	.two {
		display: grid;
		grid-template-columns: minmax(0, 1fr) 330px;
		gap: 28px;
	}
	aside > :global(section) {
		margin-bottom: 24px;
	}
	h2 {
		margin-bottom: 8px;
	}

	@media (max-width: 760px) {
		.two {
			grid-template-columns: minmax(0, 1fr);
		}
		.report {
			display: flex;
			flex-direction: column;
		}
		.report > :global(*) {
			order: 3;
		}
		.report > :global(header) {
			order: 0;
		}
	}
</style>
