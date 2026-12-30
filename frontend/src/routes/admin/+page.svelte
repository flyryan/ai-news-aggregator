<script lang="ts">
	import { onMount } from 'svelte';
	import Block from '$lib/components/admin/Block.svelte';
	import DayReport from '$lib/components/admin/DayReport.svelte';
	import Icon from '$lib/components/admin/Icon.svelte';
	import { getRunState, getToday, readBalances } from '$lib/services/adminApi';
	import { easternTime, shortDate } from '$lib/services/heroView';
	import { Loader, keepFresh } from '$lib/services/loader.svelte';
	import { allClear, recentDate, recentState, todayNotice } from '$lib/services/reportView';
	import type { AttentionItem, Balance, TodayScreen } from '$lib/types/admin';

	const today = new Loader(getToday);
	/** GitHub, which may be slow or away, holds nothing else up. */
	const run = new Loader(getRunState);
	/** A phone shows the first entry until asked for the others. */
	let showAll = $state(false);

	const items = $derived([...(run.data?.attention ?? []), ...(today.data?.attention ?? [])]);
	/** What GitHub says is unknown until it answered, and when it did not. */
	const runUnread = $derived(!!run.error || run.data?.state === 'unknown');

	const tones: Record<Balance['state'], string> = {
		ok: '',
		unjudged: '',
		low: 'low',
		empty: 'bad',
		unknown: 's',
		not_connected: 's'
	};

	/** "12:01 AM", or "Dec 29, 12:01 AM" for an earlier day. */
	function readAt(at: string, now: string): string {
		const day = new Date(at).toLocaleDateString('en-CA', { timeZone: 'America/New_York' });
		return day === now ? easternTime(at) : `${shortDate(day)}, ${easternTime(at)}`;
	}

	onMount(() => {
		today.load();
		run.load();
		// The stored readings are on the screen meanwhile. If this fails, they stay
		// there with their time.
		readBalances().then(today.load, () => {});
		return keepFresh(today, run);
	});
</script>

<svelte:head>
	<title>Today · AI News admin</title>
	<meta name="robots" content="noindex, nofollow" />
</svelte:head>

{#snippet entry(item: AttentionItem, first: boolean)}
	<div class="it entry" class:first class:rest={!first && !showAll}>
		<b>{item.title}</b>
		<p>{item.text}</p>
		<div class="row wrap">
			{#each item.links as link}
				<a
					class="btn"
					href={link.href}
					target={link.external ? '_blank' : undefined}
					rel={link.external ? 'noopener' : undefined}
				>
					{link.label}
					{#if link.external}<Icon name="external" size={14} />{/if}
				</a>
			{/each}
		</div>
	</div>
{/snippet}

{#snippet attention(screen: TodayScreen)}
	{@const clear = allClear(screen.unchecked, runUnread ? ['the daily run'] : [])}
	{#each items as item, i}{@render entry(item, i === 0)}{/each}
	{#if items.length > 1 && !showAll}
		<div class="it row sp more">
			<span class="titles">
				<b>{items.length - 1} more need{items.length === 2 ? 's' : ''} attention</b>
				<small>{items.slice(1).map((item) => item.title).join(', ')}</small>
			</span>
			<button class="lnk" onclick={() => (showAll = true)}>Show</button>
		</div>
	{/if}
	{#if !items.length}
		{#if run.data === null && !run.error}
			<p class="it s" role="status">Asking GitHub about the daily run…</p>
		{:else if clear.clear}
			<p class="it row"><span class="row ok"><Icon name="ok" /></span><b>{clear.text}</b></p>
		{:else}
			<p class="it s">{clear.text}.</p>
		{/if}
	{:else if screen.unchecked.length || runUnread}
		<p class="it s unread">
			Not checked: {[...(runUnread ? ['the daily run'] : []), ...screen.unchecked].join(', ')}.
		</p>
	{/if}
{/snippet}

{#snippet runNotice(screen: TodayScreen)}
	{@const text = todayNotice(screen.today, screen.day, run.data)}
	{#if text}
		<p class="row notice" role="status">
			<span class="row {text.tone}"><Icon name={text.icon} /></span>{text.text}
			{#if run.data?.html_url && run.data.state !== 'idle'}
				<a class="lnk" href={run.data.html_url} target="_blank" rel="noopener">GitHub</a>
			{/if}
		</p>
	{/if}
{/snippet}

<div class="screen">
	<Block loader={today} what="Today">
		{#snippet children(screen: TodayScreen)}
			<div class="two">
				<div class="report">
					{#if screen.day}
						<DayReport day={screen.day}>
							{#snippet notice()}{@render runNotice(screen)}{/snippet}
						</DayReport>
					{:else}
						<h1>No report yet</h1>
						<p>Nothing was published so far.</p>
						{@render runNotice(screen)}
					{/if}
				</div>

				<aside class="side">
					<section class="first-on-phone">
						<h2 class:quiet={items.length > 0}>Needs attention</h2>
						{@render attention(screen)}
					</section>
					<section>
						<h2>Balances</h2>
						{#each screen.balances as balance (balance.vendor)}
							<div class="it">
								<div class="row sp">
									<b>{balance.label}</b>
									<b class={tones[balance.state]}>
										{balance.text ??
											(balance.state === 'not_connected' ? 'Not connected' : 'Unknown')}
									</b>
								</div>
								<small title={balance.read_at ? `Read ${readAt(balance.read_at, screen.today)}` : undefined}>
									{balance.note}
									{#if balance.last}
										Last read: {balance.last.text}, {readAt(balance.last.read_at, screen.today)}.
									{/if}
								</small>
							</div>
						{/each}
					</section>
					<section>
						<h2>Recent days</h2>
						{#each screen.recent as row (row.date)}
							{@const state = recentState(row)}
							<svelte:element
								this={row.state === 'live' ? 'a' : 'div'}
								class="d"
								href={row.state === 'live' ? `/admin/days?date=${row.date}` : undefined}
							>
								{#if row.hero_url}<img src={row.hero_url} alt="" loading="lazy" />{:else}<i></i>{/if}
								<span>
									<b>{recentDate(row.date)}</b><br />
									<small class="tone {state.tone}">{state.text}</small>
								</span>
								<span class="s">{row.items?.toLocaleString('en-US') ?? ''}</span>
							</svelte:element>
						{:else}
							<p class="s">There are no earlier reports.</p>
						{/each}
						<p class="all"><a class="lnk" href="/admin/days">All days</a></p>
					</section>
					<!-- Until Activity and System replace the earlier page. -->
					<p><a class="lnk" href="/admin/tools">Runs, cost, previews and actions</a></p>
				</aside>
			</div>
		{/snippet}
	</Block>
</div>

<style>
	.two {
		display: grid;
		grid-template-columns: minmax(0, 1fr) 330px;
		gap: 28px;
	}
	.notice {
		margin-top: 6px;
		font-size: 14px;
	}
	.side > section {
		margin-bottom: 24px;
	}
	.side h2 {
		margin-bottom: 8px;
	}
	.it {
		padding: 12px 0;
		border-top: 1px solid var(--ln2);
	}
	.it p {
		margin: 2px 0 9px;
		font-size: 14px;
		color: var(--mut);
	}
	.more {
		display: none;
	}
	.d {
		display: grid;
		grid-template-columns: 56px 1fr auto;
		align-items: center;
		gap: 10px;
		padding: 5px 0;
		line-height: 1.35;
	}
	.d img,
	.d i {
		width: 56px;
		height: 24px;
		object-fit: cover;
		border-radius: 4px;
	}
	.d i {
		border: 1px dashed #8a8a8a;
	}
	a.d:hover b {
		text-decoration: underline;
	}
	/* After .screen small, which is grey. */
	.d .tone.ok {
		color: var(--grn);
	}
	.d .tone.low {
		color: var(--amb);
	}
	.d .tone.bad {
		color: var(--red);
	}
	.all {
		margin-top: 8px;
	}

	@media (max-width: 760px) {
		.two {
			display: flex;
			flex-direction: column;
			gap: 0;
		}
		.report,
		.side {
			display: contents;
		}
		.side > * {
			order: 3;
			margin: 20px 0 0;
		}
		.side > .first-on-phone {
			order: 1;
			margin: 14px 0;
		}
		h2.quiet {
			display: none;
		}
		.entry.first {
			padding-top: 0;
			border: 0;
		}
		.entry .btn {
			flex: 1;
		}
		.entry.rest {
			display: none;
		}
		.more {
			display: flex;
		}
		.unread {
			padding-bottom: 0;
		}
		.titles {
			display: grid;
			min-width: 0;
		}
		.titles small {
			overflow: hidden;
			text-overflow: ellipsis;
			white-space: nowrap;
		}
	}
</style>
