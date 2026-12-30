<script lang="ts">
	import { onMount } from 'svelte';
	import Block from '$lib/components/admin/Block.svelte';
	import Icon from '$lib/components/admin/Icon.svelte';
	import QueueList from '$lib/components/admin/QueueList.svelte';
	import RunDetails from '$lib/components/admin/RunDetails.svelte';
	import { costTotal, hiddenText, historyLine, idleText, startedBy, whenText } from '$lib/services/activityView';
	import { getHistory, getMe, getRunList, getRunState } from '$lib/services/adminApi';
	import { jobText, shortDate } from '$lib/services/heroView';
	import { Loader, keepFresh } from '$lib/services/loader.svelte';
	import { costText } from '$lib/services/reportView';
	import { minutesText, runResult } from '$lib/services/rerunView';
	import { queue, runningJobs } from '$lib/stores/adminStatus';

	const MORE = 50;
	let limit = $state(MORE);
	/** The run whose details are open. */
	let open = $state<number | null>(null);

	const runs = new Loader(getRunList);
	const daily = new Loader(getRunState);
	const me = new Loader(getMe);
	const history = new Loader(() => getHistory(limit));

	const dailyRuns = $derived(daily.data?.state === 'running' || daily.data?.state === 'queued');
	const idle = $derived(
		daily.data || daily.error
			? idleText({ queue: $queue, jobs: $runningJobs, run: daily.error ? null : daily.data })
			: ''
	);

	let seen: string | undefined;
	$effect(() => {
		// Work began, went on or ended, so there is something new to list.
		if ($queue === undefined) return;
		const now = JSON.stringify([
			$queue?.map((r) => [r.id, r.state]),
			$runningJobs?.map((job) => [job.id, job.action])
		]);
		if (seen !== undefined && now !== seen) {
			runs.load();
			history.load();
		}
		seen = now;
	});

	onMount(() => {
		runs.load();
		daily.load();
		me.load();
		history.load();
		return keepFresh(runs, daily, history);
	});
</script>

<svelte:head>
	<title>Activity · AI News admin</title>
	<meta name="robots" content="noindex, nofollow" />
</svelte:head>

<div class="screen">
	<h1>Activity</h1>
	<div class="two">
		<section class="runs">
			<h2>Runs</h2>
			<Block loader={runs} what="The runs">
				{#snippet children(list)}
					{#if list.error && list.read_at}
						<div class="old row wrap sp" role="alert">
							<span>
								GitHub could not be read. These are the runs as of {whenText(list.read_at)}.
								<small>{list.error}</small>
							</span>
							<button class="btn" onclick={runs.load}>Retry</button>
						</div>
					{:else if list.error}
						<div class="old row wrap sp" role="alert">
							<span><b>The runs could not be read.</b> {list.error}</span>
							<button class="btn" onclick={runs.load}>Retry</button>
						</div>
					{/if}
					{#if list.runs?.length}
						<div class="box">
							<table>
								<thead>
									<tr>
										<th>Report</th>
										<th>Started</th>
										<th>By</th>
										<th>Result</th>
										<th class="n">Time</th>
										<th class="n">Cost</th>
										<th><span class="sr-only">Details</span></th>
									</tr>
								</thead>
								<tbody>
									{#each list.runs as run (run.id)}
										{@const result = runResult(run)}
										{@const report = run.date ? shortDate(run.date) : 'Unknown'}
										<tr>
											<td class="date"><b>{report}</b></td>
											<td>{whenText(run.began)}</td>
											<td>{startedBy(run.by)}</td>
											<td class="result">
												<span class="row">
													<span class="row {result.tone}"><Icon name={result.icon} /></span>{result.text}
												</span>
											</td>
											<td class="n">{minutesText(run.seconds)}</td>
											<td class="n">{result.icon === 'spinner' && run.cost_usd === null ? '' : costText(run.cost_usd)}</td>
											<td class="n more">
												<button
													class="lnk"
													aria-expanded={open === run.id}
													aria-label="Details of the run for {report}, {whenText(run.began)}"
													onclick={() => (open = open === run.id ? null : run.id)}
													>{open === run.id ? 'Close' : 'Details'}</button
												>
											</td>
										</tr>
										{#if open === run.id}
											<tr class="open"><td colspan="7"><RunDetails {run} /></td></tr>
										{/if}
									{/each}
								</tbody>
							</table>
						</div>
					{:else if list.runs}
						<p class="s">GitHub lists no runs.</p>
					{/if}
					{#if list.runs}
						<p class="s foot">{[hiddenText(list.hidden), costTotal(list.runs)].filter(Boolean).join(' ')}</p>
					{/if}
				{/snippet}
			</Block>
		</section>

		<aside class="side">
			<QueueList title="Running and queued">
				{#if dailyRuns && daily.data}
					<div class="it row sp">
						<span>
							<b>{daily.data.report_date ? shortDate(daily.data.report_date) : 'Daily run'}</b><br />
							<small>
								{daily.data.state === 'queued'
									? 'Waiting for GitHub to start it'
									: `Running${daily.data.started_at ? ` since ${whenText(daily.data.started_at)}` : ''}`}
							</small>
						</span>
						{#if daily.data.html_url}
							<a class="lnk" href={daily.data.html_url} target="_blank" rel="noopener">Open in GitHub</a>
						{/if}
					</div>
				{/if}
				{#each $runningJobs ?? [] as job (`${job.action} ${job.target}`)}
					{@const work = jobText(job)}
					<div class="it row sp">
						<span>
							<b>{work.text}</b><br />
							<small>{job.started_at ? `Since ${whenText(job.started_at)}` : 'Running'}</small>
						</span>
						{#if work.href}<a class="lnk" href={work.href}>Show</a>{/if}
					</div>
				{/each}
				{#if idle}<p class="it s">{idle}</p>{/if}
			</QueueList>

			<section>
				<h2>History</h2>
				<Block loader={history} what="The history">
					{#snippet children(past)}
						{#each past.entries as entry, i (entry.id ?? `${entry.started_at} ${i}`)}
							{@const line = historyLine(entry, me.data?.email ?? null)}
							<div class="it">
								<b>{line.text}</b><br />
								<small>{line.when}</small>
								{#if line.note}<p class:bad={line.bad}>{line.note}</p>{/if}
							</div>
						{:else}
							<p class="it s">Nothing was done here yet.</p>
						{/each}
						{#if past.more}
							<button
								class="btn show"
								onclick={() => {
									limit += MORE;
									history.load();
								}}>Show more</button
							>
						{/if}
					{/snippet}
				</Block>
			</section>
		</aside>
	</div>
</div>

<style>
	.two {
		display: grid;
		grid-template-columns: minmax(0, 1fr) 400px;
		gap: 28px;
		margin-top: 14px;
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
	.result {
		width: 40%;
		white-space: normal;
	}
	.n {
		text-align: right;
	}
	.open td {
		padding: 0;
		border: 0;
	}
	.old {
		margin-bottom: 14px;
		padding: 10px 14px;
		font-size: 14px;
		background: var(--ambt);
		border-radius: 8px;
	}
	.old small {
		display: block;
	}
	.foot {
		margin-top: 10px;
	}
	.side > :global(section) {
		margin-bottom: 24px;
	}
	.it {
		padding: 12px 0;
		border-top: 1px solid var(--ln2);
	}
	.it p {
		margin-top: 2px;
		font-size: 14px;
		color: var(--mut);
		overflow-wrap: anywhere;
	}
	.it p.bad {
		color: var(--red);
	}

	@media (max-width: 760px) {
		.two {
			display: flex;
			flex-direction: column;
			gap: 0;
		}
		.side {
			display: contents;
		}
		.side > :global(section) {
			order: 3;
			margin: 0 0 22px;
		}
		.side > :global(#queue) {
			order: 1;
		}
		.runs {
			order: 2;
			margin-bottom: 22px;
		}
		.box {
			overflow: visible;
		}
		table,
		tbody {
			display: block;
		}
		thead {
			display: none;
		}
		tr {
			position: relative;
			display: flex;
			flex-wrap: wrap;
			gap: 2px 8px;
			padding: 10px 72px 10px 14px;
			border-top: 1px solid var(--ln);
		}
		tr:first-child {
			border: 0;
		}
		td {
			padding: 0;
			border: 0;
			font-size: 13px;
			color: var(--mut);
		}
		td.date {
			order: -2;
			font-size: 15px;
			color: var(--ink);
		}
		.result {
			order: -1;
			flex: 1 1 60%;
			width: auto;
			font-size: 14px;
			color: var(--ink);
		}
		.more {
			position: absolute;
			inset: 0 14px 0 auto;
			display: grid;
			align-items: center;
		}
		.more .lnk {
			height: 44px;
		}
		.open {
			display: block;
			padding: 0 14px;
			border: 0;
		}
		.open td {
			display: block;
		}
	}
</style>
