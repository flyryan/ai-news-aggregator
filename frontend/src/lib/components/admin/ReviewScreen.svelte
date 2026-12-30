<!-- The new report of a re-run beside the live one, and the decision about it. -->
<script lang="ts">
	import { onMount } from 'svelte';
	import Block from '$lib/components/admin/Block.svelte';
	import Icon from '$lib/components/admin/Icon.svelte';
	import Steps from '$lib/components/admin/Steps.svelte';
	import {
		discardReview,
		getReview,
		keepReview,
		publishReview,
		undoReviewHero
	} from '$lib/services/adminApi';
	import { longDate, shortDate } from '$lib/services/heroView';
	import { Loader, keepFresh } from '$lib/services/loader.svelte';
	import {
		change,
		finishedText,
		isPublishing,
		isRunning,
		newProblems,
		phaseText,
		publishRerunSteps
	} from '$lib/services/rerunView';
	import { queue, refreshJobs } from '$lib/stores/adminStatus';
	import type { Review } from '$lib/types/admin';

	/** The parent makes a new screen for another re-run. */
	let { id }: { id: number } = $props();

	const POLL_MS = 3000;
	const review = new Loader(() => getReview(id));

	let busy = $state(false);
	let problem = $state<string | null>(null);
	/** A phone shows one of the two heroes at a time. */
	let side = $state<'live' | 'new'>('new');
	/** This screen saw it being published, so it shows the end of that too. */
	let watched = $state(false);
	let publishDialog = $state<HTMLDialogElement>();
	let discardDialog = $state<HTMLDialogElement>();

	const data = $derived(review.data);
	const report = $derived(data?.report ?? null);
	const date = $derived(data ? longDate(data.date) : '');
	const deciding = $derived(data?.state === 'ready');
	/** The host has it already, and readers do not, so there is nothing to compare. */
	const deploying = $derived(data?.state === 'deploying');
	const another = $derived($queue?.find((r) => r.state === 'ready' && r.id !== id));

	$effect(() => {
		if (!data || !isPublishing(data)) return;
		watched = true;
		const timer = setInterval(review.load, POLL_MS);
		return () => clearInterval(timer);
	});

	onMount(() => {
		review.load();
		return keepFresh(review);
	});

	async function act(call: () => Promise<Review>) {
		publishDialog?.close();
		discardDialog?.close();
		busy = true;
		problem = null;
		try {
			await call();
		} catch (e) {
			problem = e instanceof Error ? e.message : 'That did not work.';
		}
		await Promise.all([review.load(), refreshJobs()]);
		busy = false;
	}

	/** What was on the screen when the dialog opened is what gets published. */
	let shown = $state<{ report: string; live: string } | null>(null);
	function askToPublish() {
		if (!report) return;
		shown = { report: report.id, live: report.live_id };
		publishDialog?.showModal();
	}
	const publish = () => {
		const seen = shown;
		if (seen) act(() => publishReview(id, seen.report, seen.live));
	};

	const number = (count: number | null | undefined) => count?.toLocaleString('en-US') ?? 'Unknown';
	const ended: Record<string, string> = {
		discarded: 'You discarded this report. The live report did not change.',
		removed: 'This re-run was taken out of the queue.',
		waiting: 'This re-run is still in the queue.'
	};
</script>

{#snippet buttons(data: Review)}
	{#if report && !deploying}
		<button
			class="btn discard"
			disabled={busy || !deciding}
			onclick={() => discardDialog?.showModal()}>Discard</button
		>
		<a class="btn" href={report.page_url} target="_blank" rel="noopener">
			See the new page <span class="wide"><Icon name="external" size={14} /></span>
		</a>
		{#if deciding}
			<a class="btn phone" href="/admin/hero?date={data.date}&review={data.name}">
				<Icon name="pencil" />Edit hero
			</a>
		{/if}
		<button
			class="btn pri"
			disabled={busy || !deciding || report.live_changed || !!review.error}
			onclick={askToPublish}>Publish {date}</button
		>
	{/if}
{/snippet}

{#snippet stories(names: string[] | undefined, none: string)}
	{#if names?.length}
		<ol>
			{#each names as name}<li>{name}</li>{/each}
		</ol>
	{:else}
		<p class="s">{none}</p>
	{/if}
{/snippet}

<div class="screen">
	<Block loader={review} what="The new report">
		{#snippet children(data: Review)}
			<header class="row sp">
				<div>
					<h1>
						{#if deploying}Publishing the new {date}
						{:else if report}
							<span class="wide">Review the new {date}</span>
							<span class="phone">Review {date}</span>
						{:else if data.state === 'live'}{date} is live
						{:else}Re-run of {date}{/if}
					</h1>
					{#if deciding}
						<p class="lead">
							<span class="wide">{finishedText(data)}</span>
							{report?.live
								? 'The current report stays live until you publish.'
								: 'This date has no report until you publish.'}
						</p>
					{/if}
				</div>
				<div class="row on-wide">{@render buttons(data)}</div>
			</header>

			{#if problem}
				<p class="note red" role="alert"><Icon name="failed" /><span>{problem}</span></p>
			{/if}
			{#if data.publish_error && deciding}
				<p class="note red" role="alert">
					<Icon name="failed" />
					<span><b>The new report was not published.</b> {data.publish_error}</span>
				</p>
			{/if}
			{#if data.state === 'unknown'}
				<p class="note amb" role="status">
					<Icon name="warning" />
					<span><b>It is not known whether the new report is live.</b> {data.reason ?? ''}</span>
				</p>
			{:else if isPublishing(data) || (data.state === 'live' && watched)}
				<Steps label="Publishing {date}" steps={publishRerunSteps(data)} />
			{/if}

			{#if !report || deploying}
				<p class="after">
					{#if deploying}
						The new report is saved. {data.reason ?? 'The public site does not show it yet.'}
					{:else if data.state === 'live'}The public site shows the new report.
					{:else if isRunning(data)}{phaseText(data)}. There is nothing to review yet.
					{:else}{ended[data.state] ?? data.reason ?? 'There is nothing to review.'}{/if}
				</p>
				<div class="row wrap after">
					<a class="btn" href="/admin/days?date={data.date}">Go to {shortDate(data.date)}</a>
					{#if another}
						<a class="btn" href="/admin/review?id={another.id}">Review {shortDate(another.date)}</a>
					{/if}
				</div>
			{:else}
				{#if report.live_changed}
					<div class="note amb" role="alert">
						<Icon name="warning" />
						<span>
							<b>The live report changed after this run started.</b> The one that is live now is shown
							here. Publishing would replace it, so say first which one you want.
						</span>
						<span class="row wrap">
							<button
								class="btn"
								disabled={busy}
								onclick={() => act(() => keepReview(id, report.live_id))}>Keep the new report</button
							>
							<button class="btn" disabled={busy} onclick={() => discardDialog?.showModal()}
								>Discard it</button
							>
						</span>
					</div>
				{/if}
				{#each newProblems(report) as wrong}
					<p class="note amb">
						<Icon name="alert" />
						<span><b>{wrong.label} has a problem in the new report.</b> {wrong.text}</span>
					</p>
				{/each}

				<div class="seg phone" role="group" aria-label="Which hero">
					<button aria-pressed={side === 'live'} onclick={() => (side = 'live')}>Live now</button>
					<button aria-pressed={side === 'new'} onclick={() => (side = 'new')}>New</button>
				</div>

				<div class="c2 heroes" data-side={side}>
					<section class="live">
						<h2>Live now</h2>
						{#if report.live?.hero_url}
							<img src={report.live.hero_url} width="1280" height="548" alt="Live hero for {date}" />
						{:else}
							<p class="box none">
								{report.live ? 'The live report has no hero.' : 'There is no report for this date.'}
							</p>
						{/if}
					</section>
					<section class="new">
						<h2>New</h2>
						<div class="hero">
							{#if report.new.hero_url}
								<img src={report.new.hero_url} width="1280" height="548" alt="New hero for {date}" />
							{:else}
								<p class="box none">The new report has no hero.</p>
							{/if}
							{#if deciding}
								<a class="btn edit" href="/admin/hero?date={data.date}&review={data.name}">
									<Icon name="pencil" />Edit hero
								</a>
							{/if}
						</div>
						{#if report.new.hero_edited && deciding}
							<p class="edited">
								You edited this hero.
								<button class="lnk" disabled={busy} onclick={() => act(() => undoReviewHero(id))}
									>Use the run's own hero</button
								>
							</p>
						{/if}
					</section>
				</div>

				<div class="c2">
					<div class="box table">
						<table>
							<thead>
								<tr>
									<th>Source</th>
									<th class="n">Live<span class="wide">{' now'}</span></th>
									<th class="n">New</th>
									<th class="n wide-cell">Change</th>
								</tr>
							</thead>
							<tbody>
								{#each report.sources as source (source.name)}
									{@const by = change(source)}
									<tr
										class:minor={['bluesky', 'mastodon'].includes(source.name) &&
											['ok', 'expected'].includes(source.new.status)}
									>
										<th scope="row">{source.label}</th>
										<td class="n">{report.live ? number(source.live?.count) : 'None'}</td>
										<td class="n"><b>{number(source.new.count)}</b></td>
										<td class="n wide-cell {by.tone === 'none' ? 's' : by.tone}">{by.text}</td>
									</tr>
								{/each}
							</tbody>
						</table>
					</div>
					<div class="phone phone-buttons">{@render buttons(data)}</div>
					<div class="box tops">
						<section>
							<h2>Top stories live now</h2>
							{@render stories(report.live?.stories, 'There are none.')}
						</section>
						<section>
							<h2>New top stories</h2>
							{@render stories(report.new.stories, 'There are none.')}
						</section>
					</div>
				</div>
			{/if}
		{/snippet}
	</Block>

	<dialog bind:this={publishDialog} aria-labelledby="publish-title">
		<h1 id="publish-title">Publish the new {date}?</h1>
		<ul>
			<li>
				{report?.live
					? 'It replaces the report and the hero that are live now.'
					: 'It becomes the report for this date.'}
			</li>
			<li>The feeds and the search are updated with it. Other days stay as they are.</li>
		</ul>
		<div class="row end">
			<button class="btn" onclick={() => publishDialog?.close()}>Cancel</button>
			<button class="btn pri" onclick={publish}>Publish {date}</button>
		</div>
	</dialog>

	<dialog bind:this={discardDialog} aria-labelledby="discard-title">
		<h1 id="discard-title">Discard the new {date}?</h1>
		<p class="after">
			The new report and its hero are deleted. {report?.live ? 'The live report does not change.' : ''}
		</p>
		<div class="row end">
			<button class="btn" onclick={() => discardDialog?.close()}>Cancel</button>
			<button class="btn pri" onclick={() => act(() => discardReview(id))}>Discard the new report</button>
		</div>
	</dialog>
</div>

<style>
	.lead {
		margin-top: 3px;
		color: var(--mut);
	}
	.phone {
		display: none;
	}
	.after {
		margin-top: 12px;
	}
	.note {
		display: flex;
		align-items: center;
		gap: 10px;
		margin-top: 14px;
		padding: 10px 14px;
		border-radius: 10px;
		overflow-wrap: anywhere;
	}
	.note > .row {
		margin-left: auto;
	}
	.amb {
		background: var(--ambt);
	}
	.amb > :global(svg) {
		color: var(--amb);
	}
	.red {
		background: var(--redt);
	}
	.red > :global(svg) {
		color: var(--red);
	}
	.c2 {
		display: grid;
		grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
		gap: 24px;
		margin-top: 18px;
	}
	.heroes h2 {
		margin-bottom: 8px;
	}
	/* Always the whole picture. */
	.heroes img {
		display: block;
		width: 100%;
		height: auto;
		border-radius: 12px;
	}
	.none {
		padding: 60px 20px;
		text-align: center;
	}
	.hero {
		position: relative;
	}
	.edit {
		position: absolute;
		right: 14px;
		bottom: 14px;
		color: #171717;
		background: #fff;
	}
	.edited {
		margin-top: 8px;
		font-size: 14px;
	}
	.table {
		overflow: hidden;
	}
	table {
		width: 100%;
		border-collapse: collapse;
	}
	th,
	td {
		padding: 10px 14px;
		text-align: left;
	}
	thead th {
		font-size: 13px;
		font-weight: 500;
		color: var(--mut);
	}
	tbody th {
		font-weight: 600;
	}
	tbody tr {
		border-top: 1px solid var(--ln);
	}
	.n {
		text-align: right;
	}
	.tops {
		display: grid;
		grid-template-columns: 1fr 1fr;
		align-content: start;
		gap: 24px;
		padding: 16px 20px;
	}
	.tops ol {
		margin-top: 6px;
		padding-left: 20px;
		list-style: decimal;
	}
	.tops li {
		margin: 6px 0;
	}

	@media (max-width: 760px) {
		.wide,
		.on-wide,
		.wide-cell,
		.minor,
		.edit,
		.heroes h2,
		[data-side='live'] .new,
		[data-side='new'] .live {
			display: none;
		}
		.phone {
			display: inline;
		}
		.seg.phone {
			display: flex;
			margin-top: 12px;
		}
		.seg button {
			flex: 1;
			padding: 9px 0;
		}
		.c2 {
			grid-template-columns: minmax(0, 1fr);
			gap: 14px;
			margin-top: 12px;
		}
		.heroes img {
			border-radius: 10px;
		}
		.note {
			flex-wrap: wrap;
		}
		.note > span:first-of-type {
			flex: 1;
		}
		.note > .row {
			width: 100%;
		}
		.tops {
			grid-template-columns: 1fr;
		}
		.phone-buttons {
			display: flex;
			flex-wrap: wrap;
			gap: 10px 8px;
		}
		.phone-buttons .btn {
			display: inline-flex;
			flex: 1;
			order: 1;
		}
		.phone-buttons .pri {
			flex: 1 0 100%;
			order: 0;
		}
		.phone-buttons .discard {
			flex: 1 0 100%;
			order: 2;
		}
	}
</style>
