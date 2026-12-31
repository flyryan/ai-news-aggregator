<script lang="ts">
	import { onMount } from 'svelte';
	import { updated } from '$app/state';
	import Block from '$lib/components/admin/Block.svelte';
	import HostJobView from '$lib/components/admin/HostJobView.svelte';
	import Icon from '$lib/components/admin/Icon.svelte';
	import { whenText } from '$lib/services/activityView';
	import { getAccounts, getSystem, startHostJob } from '$lib/services/adminApi';
	import { Loader, keepFresh } from '$lib/services/loader.svelte';
	import {
		accountRows,
		deployLine,
		jobLine,
		liveLine,
		pagesLine,
		panelPagesLine,
		serviceLine,
		type Line
	} from '$lib/services/systemView';
	import { refreshJobs, runningJobs } from '$lib/stores/adminStatus';
	import type { HostJob, SystemButton, SystemScreen } from '$lib/types/admin';

	const system = new Loader(getSystem);
	/** The vendors and GitHub, which may be slow, hold nothing else up. */
	const accounts = new Loader(getAccounts);

	/** The button that was pressed and is not answered yet. */
	let asking = $state<SystemButton | null>(null);
	let refusal = $state<{ button: SystemButton; text: string } | null>(null);
	/** Jobs that ran while this page was open. Their end stays on the screen. */
	let watched = $state<number[]>([]);

	async function press(button: SystemButton) {
		asking = button;
		refusal = null;
		try {
			const job = await startHostJob(button);
			if (job.id !== null) watched = [...watched, job.id];
			await Promise.all([system.load(), refreshJobs()]);
		} catch (e) {
			refusal = { button, text: e instanceof Error ? e.message : 'It could not be started.' };
		} finally {
			asking = null;
		}
	}

	function ended(job: HostJob) {
		if (job.id !== null) watched = [...watched, job.id];
		system.load();
		refreshJobs();
		// A rebuild also replaces the pages of this panel.
		if (job.action === 'rebuild-web') updated.check().catch(() => {});
	}

	/** What runs, what this page saw, and a last one that did not end well. */
	const shown = (job: HostJob | null): job is HostJob =>
		!!job && (job.state !== 'succeeded' || (job.id !== null && watched.includes(job.id)));

	let seen: string | undefined;
	$effect(() => {
		// Work that was started somewhere else began or ended.
		const now = JSON.stringify($runningJobs?.map((job) => [job.id, job.action]));
		if (seen !== undefined && now !== seen) system.load();
		seen = now;
	});

	onMount(() => {
		system.load();
		accounts.load();
		return keepFresh(system, accounts);
	});
</script>

<svelte:head>
	<title>System · AI News admin</title>
	<meta name="robots" content="noindex, nofollow" />
</svelte:head>

{#snippet value({ text, tone }: Line)}
	<span class="value">
		{#if tone !== 'none'}
			<span class="row {tone}">
				<Icon name={tone === 'ok' ? 'ok' : tone === 'bad' ? 'failed' : 'alert'} />
			</span>
		{/if}
		<span>{text}</span>
	</span>
{/snippet}

{#snippet button(screen: SystemScreen, name: SystemButton, label: string, primary: boolean)}
	<button
		class="btn"
		class:pri={primary}
		disabled={asking !== null || screen.jobs[name]?.state === 'running'}
		onclick={() => press(name)}>{label}</button
	>
{/snippet}

{#snippet jobs(screen: SystemScreen, names: SystemButton[])}
	{#each names as name (name)}
		{@const job = screen.jobs[name]}
		{#if refusal?.button === name}
			<p class="refusal bad" role="alert">It was not started. {refusal.text}</p>
		{/if}
		{#if shown(job)}
			{#if job.id !== null}
				{#key job.id}<HostJobView job={{ ...job, id: job.id }} onend={ended} />{/key}
			{:else}
				<div class="elsewhere">
					<span class="row"><Icon name="spinner" /><b>{jobLine(job).title}</b></span>
					<p>It was not started from this page, so its output is not here.</p>
				</div>
			{/if}
		{/if}
	{/each}
{/snippet}

<div class="screen">
	<h1>System</h1>
	{#if updated.current}
		<p class="row wrap new" role="status">
			This page has a newer version.
			<button class="btn" onclick={() => location.reload()}>Load it</button>
		</p>
	{/if}
	<Block loader={system} what="The versions">
		{#snippet children(screen: SystemScreen)}
			{@const { site, panel } = screen}
			{@const behind = !!site.main && site.main !== site.commit && !site.refused}
			<div class="cards">
				<section class="box card">
					<header class="row sp wrap">
						<h2>Site</h2>
						<span class="row buttons">
							{@render button(screen, 'sync', 'Sync now', behind)}
							{@render button(screen, 'rebuild', 'Rebuild site', !behind && !!site.pages.waiting)}
						</span>
					</header>
					<dl>
						<div><dt>Version live</dt><dd>{@render value(liveLine(site))}</dd></div>
						<div><dt>Last deploy</dt><dd>{@render value(deployLine(site))}</dd></div>
						<div><dt>Pages</dt><dd>{@render value(pagesLine(site.pages))}</dd></div>
					</dl>
					{@render jobs(screen, ['sync', 'rebuild'])}
				</section>
				<section class="box card">
					<header class="row sp wrap">
						<h2>Panel</h2>
						<span class="row buttons">
							{@render button(screen, 'update-panel', 'Update panel', panel.service.current === false)}
						</span>
					</header>
					<dl>
						<div><dt>Service</dt><dd>{@render value(serviceLine(panel.service))}</dd></div>
						<div><dt>Pages</dt><dd>{@render value(panelPagesLine(panel.pages))}</dd></div>
						<div>
							<dt>How it updates</dt>
							<dd>Tested first. If the test fails, this version keeps running.</dd>
						</div>
					</dl>
					{@render jobs(screen, ['update-panel'])}
				</section>
			</div>
		{/snippet}
	</Block>

	<h2 class="sr-only">Accounts</h2>
	<Block loader={accounts} what="The accounts">
		{#snippet children(read)}
			<div class="box">
				<table>
					<thead>
						<tr>
							<th>Account</th>
							<th>Balance</th>
							<th>Recent use</th>
							<th>What happens next</th>
							<th>Connection</th>
							<th><span class="sr-only">Link</span></th>
						</tr>
					</thead>
					<tbody>
						{#each accountRows(read) as row (row.name)}
							<tr>
								<td class="name"><b>{row.name}</b><br /><small>{row.use}</small></td>
								<td class="balance" class:nil={row.balance === null}>
									{#if row.balance === 'Unknown'}
										<span class="s">Unknown</span>
									{:else}<b class={row.tone}>{row.balance ?? ''}</b>{/if}
								</td>
								<td class="recent" class:nil={row.recent === null}>
									<span class:s={row.recent === 'Unknown'}>{row.recent ?? ''}</span>
								</td>
								<td class="next">
									{row.next}
									{#if row.last}
										<br /><small>Last read: {row.last.text}, {whenText(row.last.read_at)}</small>
									{/if}
								</td>
								<td class="connection">
									{#if row.connection.tone === 'none'}
										<span class="s">{row.connection.text}</span>
									{:else}{@render value(row.connection)}{/if}
								</td>
								<td class="link" class:nil={!row.link}>
									{#if row.link}
										<a class="btn" href={row.link.href} target="_blank" rel="noopener">
											{row.link.label}<span class="sr-only"> for {row.name}</span>
											<Icon name="external" size={14} />
										</a>
									{/if}
								</td>
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		{/snippet}
	</Block>
</div>

<style>
	.new {
		margin-top: 10px;
		font-size: 14px;
	}
	.cards {
		display: grid;
		grid-template-columns: repeat(2, minmax(0, 1fr));
		gap: 20px;
		align-items: start;
		margin: 14px 0 20px;
	}
	.card {
		padding: 18px 20px 8px;
	}
	.card header {
		margin-bottom: 12px;
	}
	dl > div {
		display: grid;
		grid-template-columns: 154px minmax(0, 1fr);
		gap: 16px;
		padding: 8px 0;
		line-height: 22px;
		border-top: 1px solid var(--ln);
	}
	dt {
		font-size: 13px;
		color: var(--mut);
	}
	.value {
		display: flex;
		gap: 9px;
	}
	.value > .row {
		align-self: start;
		height: 22px;
	}
	.refusal,
	.elsewhere {
		padding: 11px 0;
		font-size: 14px;
		border-top: 1px solid var(--ln);
	}
	.elsewhere p {
		color: var(--mut);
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
	}
	td {
		border-top: 1px solid var(--ln);
	}
	.link {
		text-align: right;
	}

	@media (max-width: 760px) {
		.cards {
			grid-template-columns: minmax(0, 1fr);
			gap: 14px;
			margin-bottom: 14px;
		}
		.card {
			padding: 14px 14px 4px;
		}
		.buttons {
			width: 100%;
		}
		.buttons .btn {
			flex: 1;
		}
		dl > div {
			grid-template-columns: minmax(0, 1fr);
			gap: 1px;
		}
		table,
		tbody {
			display: block;
		}
		thead,
		td.nil {
			display: none;
		}
		tr {
			display: grid;
			grid-template-columns: minmax(0, 1fr) auto;
			grid-template-areas: 'name balance' 'next recent' 'connection connection' 'link link';
			gap: 6px 12px;
			padding: 12px 14px;
			border-top: 1px solid var(--ln);
		}
		tr:first-child {
			border: 0;
		}
		td {
			padding: 0;
			border: 0;
			font-size: 14px;
		}
		.name {
			grid-area: name;
		}
		.balance {
			grid-area: balance;
			font-size: 15px;
			text-align: right;
		}
		.recent {
			grid-area: recent;
			text-align: right;
			color: var(--mut);
		}
		/* Without the head of the table, "Unknown" alone does not say what is. */
		.balance:has(.s)::before,
		.recent:has(.s)::before,
		.connection:has(.s)::before {
			content: 'Balance: ';
			font-size: 13px;
			color: var(--mut);
		}
		.recent:has(.s)::before {
			content: 'Use: ';
		}
		.connection:has(.s)::before {
			content: 'Connection: ';
		}
		.next {
			grid-area: next;
		}
		.connection {
			grid-area: connection;
		}
		.link {
			grid-area: link;
		}
		.link .btn {
			width: 100%;
		}
	}
</style>
