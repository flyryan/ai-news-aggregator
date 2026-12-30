<!-- Every run that made, or should have made, the report of one date. -->
<script lang="ts">
	import Icon from '$lib/components/admin/Icon.svelte';
	import { easternTime, shortDate } from '$lib/services/heroView';
	import { costText } from '$lib/services/reportView';
	import { minutesText, runBy, runResult } from '$lib/services/rerunView';
	import type { DayRuns } from '$lib/types/admin';

	let { runs }: { runs: DayRuns } = $props();

	const began = (at: string) =>
		`${shortDate(new Date(at).toLocaleDateString('en-CA', { timeZone: 'America/New_York' }))}, ${easternTime(at)}`;
</script>

<section>
	<h2>Runs for this date</h2>
	{#if runs.error}
		<p class="s">The runs could not be read. {runs.error}</p>
	{:else if !runs.runs.length}
		<p class="s">GitHub lists no run that is known to be for this date.</p>
	{:else}
		<div class="box">
			<table>
				<thead>
					<tr>
						<th>Started</th>
						<th>Started by</th>
						<th>Result</th>
						<th class="n">Time</th>
						<th class="n">Cost</th>
						<th><span class="sr-only">Link</span></th>
					</tr>
				</thead>
				<tbody>
					{#each runs.runs as run (run.id)}
						{@const result = runResult(run)}
						<tr>
							<td><b>{began(run.began)}</b></td>
							<td>{runBy(run)}</td>
							<td>
								<span class="row">
									<span class="row {result.tone}"><Icon name={result.icon} /></span>{result.text}
								</span>
							</td>
							<td class="n">{minutesText(run.seconds)}</td>
							<td class="n cost">{result.icon === 'spinner' && run.cost_usd === null ? '' : costText(run.cost_usd)}</td>
							<td class="n">
								<a class="lnk" href={run.html_url} target="_blank" rel="noopener">Open in GitHub</a>
							</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{/if}
</section>

<style>
	section {
		margin-top: 22px;
	}
	h2 {
		margin-bottom: 8px;
	}
	.box {
		overflow-x: auto;
	}
	table {
		width: 100%;
		border-collapse: collapse;
	}
	th {
		font-size: 13px;
		font-weight: 500;
		text-align: left;
		color: var(--mut);
	}
	th,
	td {
		padding: 10px 14px;
		white-space: nowrap;
	}
	td {
		border-top: 1px solid var(--ln);
	}
	.n {
		text-align: right;
	}

	@media (max-width: 760px) {
		table,
		tbody {
			display: block;
		}
		thead {
			display: none;
		}
		tr {
			display: flex;
			flex-wrap: wrap;
			gap: 2px 10px;
			padding: 10px 14px;
			border-top: 1px solid var(--ln);
		}
		tr:first-child {
			border: 0;
		}
		td {
			padding: 0;
			border: 0;
			font-size: 14px;
			white-space: normal;
		}
		td:first-child {
			width: 100%;
		}
		.cost:not(:empty)::before {
			content: 'Cost: ';
		}
	}
</style>
