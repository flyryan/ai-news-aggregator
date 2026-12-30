<script lang="ts">
	import { onMount, untrack } from 'svelte';
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import Block from '$lib/components/admin/Block.svelte';
	import { getSourceDay, getSources } from '$lib/services/adminApi';
	import { longDate } from '$lib/services/heroView';
	import { Loader, keepFresh } from '$lib/services/loader.svelte';
	import {
		cellLook,
		cellTitle,
		dayTitle,
		newestProblem,
		shortCount
	} from '$lib/services/reportView';
	import type { SourceDay, SourceGrid } from '$lib/types/admin';

	const RANGES = [30, 90, 180];

	const params = $derived($page.url.searchParams);
	const range = $derived(RANGES.find((days) => String(days) === params.get('days')) ?? 30);
	const grid = new Loader(() => getSources(range));

	/** The chosen cell, or the newest one with a problem. */
	const chosen = $derived.by(() => {
		const source = params.get('source');
		const date = params.get('date');
		if (source && date) return { source, date };
		return grid.data && newestProblem(grid.data);
	});
	const source = $derived(chosen?.source);
	const date = $derived(chosen?.date);
	const detail = new Loader(() => getSourceDay(source ?? '', date ?? ''));

	let scroller = $state<HTMLElement>();

	const link = (change: { days?: number; source?: string; date?: string }) => {
		const next = new URLSearchParams(params);
		for (const [key, value] of Object.entries(change)) next.set(key, String(value));
		return `/admin/sources?${next}`;
	};

	/** A letter and a number for a month; only the months when there is no room. */
	const letter = (date: string) =>
		new Date(`${date}T12:00:00Z`).toLocaleDateString('en-US', { timeZone: 'UTC', weekday: 'narrow' });
	const month = (date: string) =>
		new Date(`${date}T12:00:00Z`).toLocaleDateString('en-US', { timeZone: 'UTC', month: 'short' });

	$effect(() => {
		void range;
		untrack(grid.restart);
	});
	$effect(() => {
		if (source && date) untrack(detail.restart);
	});
	// The newest days are at the right end, which a phone would not show.
	$effect(() => {
		if (grid.data && scroller) scroller.scrollLeft = scroller.scrollWidth;
	});
	onMount(() => keepFresh(grid));
</script>

<svelte:head>
	<title>Sources · AI News admin</title>
	<meta name="robots" content="noindex, nofollow" />
</svelte:head>

<div class="screen">
	<div class="row sp top">
		<h1>Sources</h1>
		<div class="seg" role="group" aria-label="How many days">
			{#each RANGES as days (days)}
				<button
					aria-pressed={range === days}
					onclick={() => goto(link({ days }), { replaceState: true })}
					>{days}{days === 30 ? ' days' : ''}</button
				>
			{/each}
		</div>
	</div>

	<Block loader={grid} what="The sources">
		{#snippet children(data: SourceGrid)}
			{#if data.dates.length}
				<div class="box grid" class:small={range > 30} bind:this={scroller}>
					<table>
						<thead>
							<tr>
								<th class="h"><span class="sr-only">Source</span></th>
								{#each data.dates as date (date)}
									<th class="c">
										{#if range === 30}
											{letter(date)}<br />{Number(date.slice(8))}
										{:else if date.endsWith('-01')}
											<span class="month">{month(date)}</span>
										{/if}
									</th>
								{/each}
							</tr>
						</thead>
						<tbody>
							{#each data.sources as row (row.name)}
								<tr>
									<th class="h" scope="row">{row.label}</th>
									{#each row.cells as cell, i (data.dates[i])}
										{@const look = cellLook(cell)}
										{@const day = data.dates[i]}
										{@const title = cellTitle(row.label, day, cell)}
										<td
											class="c {look.kind}"
											class:on={source === row.name && date === day}
											style:--shade={look.shade}
										>
											{#if cell}
												<a
													href={link({ source: row.name, date: day })}
													data-sveltekit-replacestate
													data-sveltekit-noscroll
													data-sveltekit-keepfocus
													aria-label={title}
													aria-current={source === row.name && date === day ? 'true' : undefined}
													{title}
												>
													{#if range === 30}{cell.count === null ? '?' : shortCount(cell.count)}{/if}
												</a>
											{:else}
												<span {title}><span class="sr-only">No report</span></span>
											{/if}
										</td>
									{/each}
								</tr>
							{/each}
						</tbody>
					</table>
				</div>

				<div class="row wrap key s">
					<span><i class="fine" style:--shade="0.42"></i>Usual or more</span>
					<span><i class="fine" style:--shade="0.12"></i>Below usual</span>
					<span><i class="cut"></i>Cut short</span>
					<span><i class="low"></i>Far below usual</span>
					<span><i class="failed"></i>Failed</span>
					<span><i class="unknown"></i>Unknown</span>
					<span><i class="none"></i>No report</span>
				</div>
			{:else}
				<p>Nothing was published so far.</p>
			{/if}
		{/snippet}
	</Block>

	{#if chosen}
		<div class="box detail">
			<Block loader={detail} what="This source">
				{#snippet children(data: SourceDay)}
					<div class="row sp wrap">
						<div class="text">
							<h2>{data.label}, {dayTitle(data.date)}</h2>
							{#if data.published}
								<p>
									{data.count_text ? `${data.count_text}.` : 'Its count is unknown.'}
									{data.reasons.join(' ')}
									{#if data.status === 'ok' && data.usual !== null}
										The usual count is {data.usual.toLocaleString('en-US')}.
									{/if}
								</p>
								{#each data.notes as note}<p class="s">{note}</p>{/each}
							{:else}
								<p>There is no report for this date.</p>
							{/if}
						</div>
						{#if data.published}
							<a class="btn" href="/admin/days?date={data.date}">Open {longDate(data.date)}</a>
						{/if}
					</div>
					{#if data.feeds.length}
						<ul>
							{#each data.feeds as feed (feed.name)}
								<li class="row sp"><span>{feed.name}</span><b>{feed.count.toLocaleString('en-US')}</b></li>
							{/each}
						</ul>
					{/if}
					{#if data.gone.length}
						<p class="s gone">
							{data.gone.length} account{data.gone.length === 1 ? '' : 's'} could not be read: {data.gone.join(', ')}.
						</p>
					{/if}
				{/snippet}
			</Block>
		</div>
	{:else if grid.data?.dates.length}
		<p class="s hint">No source had a problem in these days. Choose a day to see what came in.</p>
	{/if}
</div>

<style>
	.top {
		margin-bottom: 16px;
	}
	.screen {
		--failed: #f7b5ba;
		--low: #f7b98b;
		--cut: #f9dca4;
	}
	:global(.dark) .screen {
		--failed: #8a2b36;
		--low: #83481c;
		--cut: #6b5118;
	}
	.grid {
		padding: 16px 16px 16px 0;
		overflow-x: auto;
	}
	table {
		width: 100%;
		border-collapse: collapse;
	}
	.c {
		min-width: 40px;
		padding: 0;
		font-size: 12px;
		text-align: center;
		border: 2px solid var(--sf);
	}
	th.c {
		padding: 9px 0;
		font-weight: 500;
		color: var(--mut);
	}
	.c a,
	.c > span {
		display: block;
		min-height: 36px;
		padding: 9px 0;
	}
	.h {
		position: sticky;
		left: 0;
		z-index: 1;
		padding: 0 10px 0 20px;
		font-weight: 600;
		text-align: left;
		background: var(--sf);
	}
	.small .c {
		min-width: 6px;
		border-width: 2px 1px;
	}
	.small th.c {
		max-width: 0;
		padding: 4px 0;
	}
	.month {
		display: block;
		white-space: nowrap;
	}
	.fine {
		background: rgb(16 185 129 / var(--shade));
	}
	.failed {
		background: var(--failed);
	}
	/* .low is a text colour elsewhere. */
	td.low,
	i.low {
		color: inherit;
		background: var(--low);
	}
	.cut {
		background: var(--cut);
	}
	td.failed,
	td.low,
	td.cut {
		font-weight: 700;
	}
	.unknown {
		background: var(--btn);
	}
	td.none > span {
		outline: 1px dashed #8a8a8a;
		outline-offset: -1px;
	}
	td.on a {
		outline: 2px solid var(--ink);
		outline-offset: -1px;
	}
	.key {
		gap: 8px 22px;
		margin-top: 14px;
	}
	.key span {
		display: inline-flex;
		align-items: center;
		gap: 6px;
	}
	.key i {
		width: 16px;
		height: 16px;
		border-radius: 4px;
	}
	.key i.none {
		border: 1px dashed #8a8a8a;
	}
	.detail {
		margin-top: 22px;
		padding: 18px 20px;
	}
	.text {
		flex: 1 1 260px;
	}
	.text p {
		margin-top: 4px;
	}
	ul {
		margin-top: 14px;
		padding-top: 10px;
		columns: 220px;
		column-gap: 32px;
		font-size: 14px;
		border-top: 1px solid var(--ln);
	}
	li {
		padding: 3px 0;
		break-inside: avoid;
	}
	li span {
		overflow: hidden;
		text-overflow: ellipsis;
		white-space: nowrap;
	}
	.gone {
		margin-top: 10px;
	}
	.hint {
		margin-top: 22px;
	}
</style>
