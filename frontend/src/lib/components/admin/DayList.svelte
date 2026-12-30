<script lang="ts">
	import { onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import Block from '$lib/components/admin/Block.svelte';
	import Icon from '$lib/components/admin/Icon.svelte';
	import { getDays } from '$lib/services/adminApi';
	import { Loader, keepFresh } from '$lib/services/loader.svelte';
	import { costText, rowDate, rowState } from '$lib/services/reportView';
	import type { DayList } from '$lib/types/admin';

	/** The parent makes a new list for the other choice. */
	let { problems }: { problems: boolean } = $props();

	/** How many pages are open. A refresh reads them all again. */
	let pages = 1;
	let loadingMore = $state(false);

	const list = new Loader<DayList>(async () => {
		let all = await getDays(problems);
		for (let read = 1; read < pages && all.more; read++) {
			const next = await getDays(problems, all.days.at(-1)?.date);
			all = {
				days: [...all.days, ...next.days],
				more: next.more,
				marks_read: all.marks_read && next.marks_read
			};
		}
		return all;
	});

	async function showOlder() {
		pages += 1;
		loadingMore = true;
		await list.load();
		if (list.error) pages -= 1;
		loadingMore = false;
	}

	const choose = (only: boolean) =>
		goto(only ? '/admin/days?show=problems' : '/admin/days', { replaceState: true });

	onMount(() => {
		list.load();
		return keepFresh(list);
	});
</script>

<div class="screen">
	<div class="row sp wrap top">
		<h1>Days</h1>
		<div class="seg" role="group" aria-label="Which days">
			<button aria-pressed={!problems} onclick={() => choose(false)}>All days</button>
			<button aria-pressed={problems} onclick={() => choose(true)}>With problems</button>
		</div>
	</div>

	<Block loader={list} what="The days">
		{#snippet children(data: DayList)}
			{#if !data.marks_read}
				<p class="s note">Which days were re-run or edited could not be read.</p>
			{/if}
			{#if data.days.length}
				<div class="box">
					<table>
						<thead>
							<tr>
								<th><span class="sr-only">Hero</span></th>
								<th>Day</th>
								<th>State</th>
								<th><span class="sr-only">Changes</span></th>
								<th class="n">Items</th>
								<th class="n">Cost</th>
							</tr>
						</thead>
						<tbody>
							{#each data.days as row (row.date)}
								{@const state = rowState(row)}
								<tr class:link={row.state === 'live'}>
									<td class="pic">
										{#if row.hero_url}<img src={row.hero_url} alt="" loading="lazy" />{:else}<i></i>{/if}
									</td>
									<td class="day">
										{#if row.state === 'live'}
											<a href="/admin/days?date={row.date}"><b>{rowDate(row.date)}</b></a>
										{:else}
											<b>{rowDate(row.date)}</b>
										{/if}
									</td>
									<td class="state">
										<span class="row {state.tone}">
											<Icon name={state.icon} /><span class="ink">{state.text}</span>
										</span>
									</td>
									<td class="tags">
										{#if row.rerun}<span class="tag">Re-run</span>{/if}
										{#if row.hero_edited}<span class="tag">Hero edited</span>{/if}
									</td>
									<td class="n items">
										{row.state === 'live' ? (row.items?.toLocaleString('en-US') ?? 'Unknown') : ''}
									</td>
									<td class="n cost">{row.state === 'live' ? costText(row.cost_usd) : ''}</td>
								</tr>
							{/each}
						</tbody>
					</table>
				</div>
				{#if data.more}
					<p class="older">
						<button class="btn" disabled={loadingMore} onclick={showOlder}>
							{loadingMore ? 'Loading…' : 'Show older days'}
						</button>
					</p>
				{/if}
			{:else}
				<p>{problems ? 'No day has a problem.' : 'Nothing was published so far.'}</p>
			{/if}
		{/snippet}
	</Block>
</div>

<style>
	.top {
		margin-bottom: 16px;
	}
	.note {
		margin-bottom: 10px;
	}
	.box {
		overflow: hidden;
	}
	table {
		width: 100%;
		border-collapse: collapse;
	}
	th {
		font-size: 13px;
		font-weight: 500;
		color: var(--mut);
		text-align: left;
	}
	th,
	td {
		padding: 10px 14px;
		border-bottom: 1px solid var(--ln);
	}
	tr:last-child td {
		border-bottom: 0;
	}
	tr.link {
		position: relative;
	}
	/* The whole row opens the day. */
	.day a::after {
		position: absolute;
		inset: 0;
		content: '';
	}
	tr.link:hover {
		background: var(--bg);
	}
	.n {
		text-align: right;
	}
	.pic {
		width: 150px;
		padding: 6px 14px;
	}
	.pic img,
	.pic i {
		display: block;
		width: 120px;
		height: 51px;
		object-fit: cover;
		border-radius: 5px;
	}
	.pic i {
		border: 1px dashed #8a8a8a;
	}
	.ink {
		color: var(--ink);
	}
	.tag {
		display: inline-block;
		padding: 2px 8px;
		font-size: 12px;
		font-weight: 600;
		background: var(--btn);
		border-radius: 6px;
	}
	.older {
		margin-top: 14px;
		text-align: center;
	}

	@media (max-width: 760px) {
		thead {
			display: none;
		}
		table,
		tbody {
			display: block;
		}
		tr {
			display: grid;
			grid-template-columns: 84px 1fr auto;
			gap: 0 12px;
			align-items: center;
			padding: 10px 12px;
			border-bottom: 1px solid var(--ln);
		}
		tr:last-child {
			border-bottom: 0;
		}
		td {
			padding: 0;
			border: 0;
		}
		.pic {
			grid-row: 1 / span 3;
			width: auto;
			align-self: start;
			padding: 3px 0 0;
		}
		.pic img,
		.pic i {
			width: 84px;
			height: 36px;
		}
		.day {
			grid-area: 1 / 2;
		}
		.items {
			grid-area: 1 / 3;
		}
		.state {
			grid-area: 2 / 2;
			font-size: 14px;
		}
		.cost {
			grid-area: 2 / 3;
			align-self: start;
			font-size: 13px;
			color: var(--mut);
		}
		.tags {
			grid-area: 3 / 2 / auto / span 2;
		}
		.tag {
			margin-top: 4px;
		}
	}
</style>
