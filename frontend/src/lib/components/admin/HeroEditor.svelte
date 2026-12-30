<script lang="ts">
	import { onDestroy, onMount } from 'svelte';
	import { goto } from '$app/navigation';
	import Icon from '$lib/components/admin/Icon.svelte';
	import Steps from '$lib/components/admin/Steps.svelte';
	import {
		discardHeroDraft,
		getHero,
		keepHeroDraft,
		makeHeroDraft,
		publishHeroDraft,
		useHeroDraft
	} from '$lib/services/adminApi';
	import {
		changedText,
		draftToShow,
		easternTime,
		elapsed,
		longDate,
		originText,
		publishSteps,
		shortDate
	} from '$lib/services/heroView';
	import { reviewUrl } from '$lib/services/rerunView';
	import { checkedAt, queue, refreshJobs } from '$lib/stores/adminStatus';
	import type { HeroDraft, HeroPage } from '$lib/types/admin';

	/** The parent makes a new editor for another date. `review` names the re-run whose
	 * new report the hero is for, instead of the live one. */
	let { date, review = null }: { date: string; review?: string | null } = $props();

	const POLL_MS = 3000;

	let hero = $state<HeroPage | null>(null);
	/** When `hero` was read, and whether a later read failed. */
	let readAt = $state<Date | null>(null);
	let stale = $state(false);
	let loadError = $state<string | null>(null);
	/** Why the last thing that was asked for did not start. */
	let actionError = $state<string | null>(null);
	let busy = $state(false);

	let instructions = $state('');
	/** "live", "draft:<number>" or "version:<commit>"; null until something is chosen. */
	let picked = $state<string | null>(null);
	let chosenDraft = $state<number | null>(null);
	/** The failed request that was set aside to look at a draft instead. */
	let setAside = $state<number | null>(null);
	/** A phone shows one image at a time; a wide screen always shows the live one too. */
	let view = $state<'live' | 'draft' | 'changes'>('draft');
	/** The job that this screen saw being published, so it can show the end of it. */
	let watched = $state<number | null>(null);

	let publishDialog = $state<HTMLDialogElement>();
	let discardDialog = $state<HTMLDialogElement>();
	let newDialog = $state<HTMLDialogElement>();
	let scene = $state('');

	const attempt = $derived(hero?.attempt?.job === setAside ? null : (hero?.attempt ?? null));
	const making = $derived(hero?.attempt?.state === 'making');
	const draft = $derived(hero && !attempt ? draftToShow(hero, chosenDraft) : undefined);
	const publish = $derived(hero?.publish ?? null);
	const publishing = $derived(!!publish && ['saving', 'deploying'].includes(publish.state));
	const start = $derived.by(() => {
		if (picked) return picked;
		if (draft && !draft.is_live) return `draft:${draft.number}`;
		return 'live';
	});
	/** Only the public site's answer makes a published picture "Live". */
	const liveName = $derived(
		review ? 'New report' : publish?.state === 'deploying' ? 'Going live' : 'Live'
	);
	const canPublish = $derived(!!draft && !draft.is_live && (!!review || !draft.live_changed));
	const back = $derived.by(() => {
		const rerun = $queue?.find((r) => r.name === review);
		return rerun ? reviewUrl(rerun) : `/admin/days?date=${date}`;
	});
	const name = $derived(draft ? `Draft ${draft.number}` : 'Draft');

	// --- reading -----------------------------------------------------------

	let timer: ReturnType<typeof setTimeout> | undefined;
	let open = true;
	let reads = 0;

	function show(page: HeroPage) {
		const before = hero;
		hero = page;
		readAt = new Date();
		checkedAt.set(readAt);
		stale = false;
		loadError = null;
		if (page.publish && ['saving', 'deploying'].includes(page.publish.state)) {
			watched = page.publish.job;
		}
		// A draft that was just finished is the one to look at.
		if (before?.attempt?.state === 'making' && !page.attempt) {
			chosenDraft = before.attempt.number;
			picked = null;
			view = 'draft';
		}
		if (before?.attempt?.state !== 'failed' && page.attempt?.state === 'failed') view = 'draft';
	}

	async function load() {
		clearTimeout(timer);
		const read = ++reads;
		try {
			const page = await getHero(date, review);
			if (read !== reads) return; // something newer was asked for meanwhile
			if (!hero && page.attempt?.mode === 'edit') {
				// Try again after a reload repeats the same request.
				instructions ||= page.attempt.instructions;
				if (exists(page, page.attempt.start_from)) picked = page.attempt.start_from;
			}
			show(page);
		} catch (e) {
			if (read !== reads) return;
			stale = hero !== null;
			loadError = e instanceof Error ? e.message : 'The hero could not be loaded.';
		}
		poll();
	}

	function poll() {
		clearTimeout(timer);
		const waiting =
			stale ||
			(hero?.attempt && hero.attempt.state !== 'failed') ||
			(hero?.publish && ['saving', 'deploying', 'unknown'].includes(hero.publish.state));
		if (open && waiting) timer = setTimeout(load, POLL_MS);
	}

	/** Whether an image to start from is still there. */
	const exists = (page: HeroPage, from: string) =>
		from === 'live' ||
		page.drafts.some((d) => !d.is_live && from === `draft:${d.number}`) ||
		!!page.versions?.some((v) => from === `version:${v.commit}`);

	// A sign-in reloads the page; keep what was typed.
	const kept = () => `hero-instructions-${review ?? date}`;
	onMount(() => {
		instructions = sessionStorage.getItem(kept()) ?? '';
		load();
	});
	$effect(() => sessionStorage.setItem(kept(), instructions));
	onDestroy(() => {
		open = false;
		clearTimeout(timer);
	});

	// --- changing ----------------------------------------------------------

	async function change(call: () => Promise<HeroPage>) {
		busy = true;
		actionError = null;
		const read = ++reads; // an older read must not overwrite the answer
		try {
			const page = await call();
			if (read === reads) show(page);
		} catch (e) {
			actionError = e instanceof Error ? e.message : 'That did not work.';
			await load();
		} finally {
			busy = false;
		}
		poll();
		refreshJobs();
	}

	function make(mode: 'edit' | 'new', text: string, from: string) {
		setAside = null;
		view = 'draft';
		return change(() => makeHeroDraft(date, { mode, instructions: text, start_from: from, review }));
	}

	const edit = () => make('edit', instructions, start);

	function tryAgain() {
		if (hero?.attempt?.mode === 'new') make('new', hero.attempt.instructions, 'live');
		else edit();
	}

	/** The same request as before, on the hero that is live now. */
	const remake = (d: HeroDraft) => {
		picked = 'live';
		return make(d.mode, d.instructions, 'live');
	};

	function generate() {
		newDialog?.close();
		make('new', scene.trim(), 'live');
	}

	function publishDraft() {
		publishDialog?.close();
		if (!hero || !draft) return;
		const { number, sha256 } = draft;
		const live = hero.live?.sha256 ?? null;
		chosenDraft = number;
		change(() => publishHeroDraft(date, number, sha256, live));
	}

	/** Nothing goes live with this, and the review can undo it. */
	async function use() {
		if (!draft) return;
		const { number, sha256 } = draft;
		await change(() => useHeroDraft(date, number, sha256));
		if (!actionError) await goto(back);
	}

	function discard() {
		discardDialog?.close();
		if (!draft) return;
		const { number } = draft;
		chosenDraft = null;
		picked = null;
		change(() => discardHeroDraft(date, number));
	}

	function keep(d: HeroDraft) {
		const live = hero?.live?.sha256;
		if (live) change(() => keepHeroDraft(date, d.number, live));
	}

	function pick(from: string, number: number | null = null) {
		picked = from;
		if (number !== null) {
			chosenDraft = number;
			if (hero?.attempt?.state !== 'making') setAside = hero?.attempt?.job ?? null;
			view = 'draft';
		}
	}

	const madeFrom = (d: HeroDraft) => {
		const text = d.mode === 'new' ? `New image. ${d.instructions}` : d.instructions;
		return `${easternTime(d.created_at)}. ${text}`.trim();
	};
</script>

{#snippet actions()}
	<button
		class="btn"
		disabled={busy || !draft || draft.is_live || publishing}
		onclick={() => discardDialog?.showModal()}
	>
		<span>Discard<span class="wide">{' draft'}</span></span>
	</button>
	{#if draft}
		<a class="btn" href={draft.page_url} target="_blank" rel="noopener">
			See it on the page <span class="wide"><Icon name="external" size={14} /></span>
		</a>
	{:else}
		<button class="btn" disabled>
			See it on the page <span class="wide"><Icon name="external" size={14} /></span>
		</button>
	{/if}
	{#if review}
		<button class="btn pri" disabled={busy || !canPublish} onclick={use}>Use this hero</button>
	{:else}
		<button
			class="btn pri"
			disabled={busy || !canPublish || publishing}
			onclick={() => publishDialog?.showModal()}>Publish hero</button
		>
	{/if}
{/snippet}

{#snippet dateField()}
	<input
		type="date"
		class="date"
		aria-label="Report date"
		value={date}
		onchange={(e) => e.currentTarget.value && goto(`/admin/hero?date=${e.currentTarget.value}`)}
	/>
{/snippet}

{#snippet option(from: string, title: string, note: string, src: string, number?: number)}
	<button
		class="dr"
		class:on={start === from}
		aria-pressed={start === from}
		onclick={() => pick(from, number)}
	>
		<img {src} alt="" loading="lazy" />
		<span><b>{title}</b><br /><small>{note}</small></span>
	</button>
{/snippet}

<div class="screen" data-view={view}>
	{#if review}<p class="back"><a class="lnk" href={back}>Back to the review</a></p>{/if}
	<div class="row sp head">
		<div>
			{#if review}
				<h1>Hero for the new {longDate(date)}</h1>
				<p class="lead">Changes only the picture. Nothing is live until you publish the new report.</p>
			{:else}
				<h1>Hero for {longDate(date)}</h1>
				<p class="lead">
					Changes only the picture. <span class="wide">The report is not re-run.</span> Nothing is live
					until you publish.
				</p>
			{/if}
		</div>
		<div class="row">
			{#if !review}<div class="on-wide">{@render dateField()}</div>{/if}
			{#if hero?.report}<div class="row on-wide">{@render actions()}</div>{/if}
		</div>
	</div>

	{#if stale && readAt}
		<p class="note amb" role="status">
			<Icon name="clock" />
			<span>Last updated {easternTime(readAt)}. Couldn't refresh. {loadError}</span>
		</p>
	{/if}
	{#if actionError}
		<p class="note red" role="alert"><Icon name="failed" /><span>{actionError}</span></p>
	{/if}

	{#if !hero}
		{#if loadError}
			<section class="box er" role="alert">
				<h2 class="row bad"><Icon name="failed" /> The hero could not be loaded</h2>
				<p>{loadError}</p>
				<button class="btn" onclick={load}>Retry</button>
			</section>
		{:else}
			<div class="c2" role="status" aria-label="Loading">
				<section class="left">
					<div class="title"><h2>Live</h2></div>
					<div class="box slot"><p class="s">Loading…</p></div>
				</section>
			</div>
		{/if}
	{:else if !hero.report}
		<section class="box er">
			<h2>No report</h2>
			<p>There is no report for this date, so there is no hero to edit.</p>
		</section>
	{:else}
		{#if publish && (publishing || (publish.state === 'live' && publish.job === watched))}
			<Steps
				label="Publishing Draft {publish.number}"
				steps={publishSteps(publish).map((step) => ({
					...step,
					note:
						step.state === 'now'
							? `${step.note}, ${elapsed(publish.elapsed)} so far. ${publish.reason}`
							: `${step.note}.`
				}))}
			/>
		{:else if publish?.state === 'failed'}
			<p class="note red" role="alert">
				<Icon name="failed" />
				<span><b>Draft {publish.number} was not published.</b> {publish.reason}</span>
			</p>
		{:else if publish && publish.state !== 'live'}
			<p class="note amb" role="status">
				<Icon name="warning" /><span><b>Draft {publish.number}.</b> {publish.reason}</span>
			</p>
		{/if}

		{#if draft?.live_changed && !publishing && !review}
			<div class="note amb changed" role="alert">
				<Icon name="warning" />
				<span
					><b>The live hero changed after {name} was made.</b> The new one is shown here. Publishing
					needs your choice first.</span
				>
				<div class="row wrap">
					<button class="btn" disabled={busy} onclick={() => draft && keep(draft)}
						>Keep this draft</button
					>
					<button class="btn" disabled={busy || making} onclick={() => draft && remake(draft)}
						>Make it again from the new hero</button
					>
				</div>
			</div>
		{/if}

		{#if attempt || draft}
			<div class="seg phone-seg">
				<button aria-pressed={view === 'live'} onclick={() => (view = 'live')}>{review ? 'Now' : 'Live'}</button>
				<button aria-pressed={view === 'draft'} onclick={() => (view = 'draft')}>Draft</button>
				{#if draft?.highlight_url}
					<button aria-pressed={view === 'changes'} onclick={() => (view = 'changes')}
						>Changes</button
					>
				{/if}
			</div>
		{/if}

		<div class="c2" class:single={!attempt && !draft}>
			<section class="left">
				<div class="title"><h2>{liveName}</h2></div>
				{#if hero.live}
					<img class="im" src={hero.live.url} alt="{liveName}: hero for {longDate(date)}" />
				{:else}
					<div class="box slot"><p>This date has no hero yet.</p></div>
				{/if}
			</section>

			<section class="right">
				<div class="title row sp">
					<h2>
						{draft && view === 'changes' && draft.highlight_url ? changedText(draft) : name}
						{#if draft?.is_live && !publishing}<span class="ok">{review ? 'is in the new report' : 'is live'}</span>{/if}
					</h2>
					{#if draft?.highlight_url}
						<div class="seg on-wide">
							<button aria-pressed={view !== 'changes'} onclick={() => (view = 'draft')}
								>Draft</button
							>
							<button aria-pressed={view === 'changes'} onclick={() => (view = 'changes')}
								>Highlight changes</button
							>
						</div>
					{/if}
				</div>
				{#if attempt?.state === 'making'}
					<div class="box slot" role="status">
						<h2 class="row">
							<Icon name="spinner" />
							{attempt.mode === 'new' ? 'Making a new image' : 'Making the edit'}
						</h2>
						<p>{elapsed(attempt.elapsed)} so far. You can leave this screen; it keeps going.</p>
					</div>
				{:else if attempt}
					<div class="box slot" role="alert">
						<h2 class="row bad">
							<Icon name="failed" />
							{attempt.state === 'failed' ? 'No draft was made' : 'Result unknown'}
						</h2>
						<p>
							{attempt.reason}
							{#if attempt.state === 'failed'}
								{attempt.mode === 'edit'
									? 'Your instruction is still below, so you can reword it and try again.'
									: ''}
								The live hero has not changed.
							{/if}
						</p>
					</div>
				{:else if draft}
					{#if view === 'changes' && draft.highlight_url}
						<img
							class="im"
							src={draft.highlight_url}
							alt="{name} with everything that did not change dimmed"
						/>
					{:else}
						<img class="im" src={draft.url} alt="{name} for {longDate(date)}" />
					{/if}
					<p class="phone-only under">{changedText(draft)}.</p>
				{:else}
					<div class="box slot">
						<h2>{hero.drafts.length ? 'No draft to review' : 'No draft yet'}</h2>
						<p>Say what should change and make a draft. It shows up here, next to the {review ? "new report's" : 'live'} hero.</p>
					</div>
				{/if}
			</section>
		</div>

		<div class="bot">
			<section>
				<label for="hero-instructions">What should change?</label>
				<textarea id="hero-instructions" class="fld" bind:value={instructions}></textarea>
				<div class="row wrap under-field">
					{#if attempt?.state === 'failed'}
						<button
							class="btn pri full"
							disabled={busy || (attempt.mode === 'edit' && !instructions.trim())}
							onclick={tryAgain}>Try again</button
						>
						{#if attempt.mode === 'new' && instructions.trim()}
							<button class="btn full" disabled={busy} onclick={edit}>Make a draft</button>
						{/if}
					{:else}
						<button
							class="btn full"
							class:pri={hero.drafts.length === 0}
							disabled={busy || making || !instructions.trim()}
							onclick={edit}>{hero.drafts.length ? 'Make another draft' : 'Make draft'}</button
						>
					{/if}
					<button
						class="btn full"
						disabled={busy || making}
						onclick={() => newDialog?.showModal()}>Generate a new image instead</button
					>
				</div>
			</section>

			{#if draft}
				<div class="phone-only phone-actions">{@render actions()}</div>
			{/if}

			<section>
				<h2 class="from">Start from</h2>
				{#each hero.drafts.filter((d) => !d.is_live) as d (d.id)}
					{@render option(
						`draft:${d.number}`,
						`Draft ${d.number}`,
						madeFrom(d),
						d.url,
						d.number
					)}
				{/each}
				{#if hero.live}
					{@render option('live', liveName, originText(hero.live, date), hero.live.url)}
				{/if}
				{#each hero.versions ?? [] as v (v.commit)}
					{@render option(`version:${v.commit}`, 'Earlier version', originText(v, date), v.url)}
				{/each}
				{#if hero.versions === null}
					<p class="s">Earlier published versions could not be read.</p>
				{/if}
			</section>
		</div>
	{/if}

	{#if !review}
		<div class="phone-only another">
			<b>Another date</b>
			{@render dateField()}
		</div>
	{/if}

	<dialog bind:this={publishDialog} aria-labelledby="publish-title">
		<h1 id="publish-title">Publish hero for {longDate(date)}?</h1>
		<ul>
			<li>{name} becomes the live hero for this date.</li>
			<li>Only the picture changes. The report stays as it is.</li>
			{#if hero?.live}
				<li>The hero that is live now stays in the list, so you can go back to it.</li>
			{/if}
		</ul>
		<div class="row end">
			<button class="btn" onclick={() => publishDialog?.close()}>Cancel</button>
			<button class="btn pri" onclick={publishDraft}>Publish hero for {shortDate(date)}</button>
		</div>
	</dialog>

	<dialog bind:this={discardDialog} aria-labelledby="discard-title">
		<h1 id="discard-title">Discard {name}?</h1>
		<p class="dialog-text">{name} is deleted. The {review ? "new report's" : 'live'} hero does not change.</p>
		<div class="row end">
			<button class="btn" onclick={() => discardDialog?.close()}>Cancel</button>
			<button class="btn pri" onclick={discard}>Discard {name}</button>
		</div>
	</dialog>

	<dialog bind:this={newDialog} aria-labelledby="new-title">
		<h1 id="new-title">Generate a new image?</h1>
		<p class="dialog-text">
			This makes a whole new picture from the day's top stories. It does not edit the current one.
			You see it as a draft first.
		</p>
		<label for="hero-scene">Describe a scene (optional)</label>
		<textarea id="hero-scene" class="fld" bind:value={scene}></textarea>
		<p class="s hint">With a description, only the description is used, not the day's stories.</p>
		<div class="row end">
			<button class="btn" onclick={() => newDialog?.close()}>Cancel</button>
			<button class="btn pri" onclick={generate}>Generate new image</button>
		</div>
	</dialog>
</div>

<style>
	.back {
		margin-bottom: 8px;
	}
	.lead {
		margin-top: 3px;
		color: var(--mut);
	}
	.head {
		gap: 8px 20px;
	}
	.date {
		height: 36px;
		padding: 0 10px;
		font-size: 14px;
		color: inherit;
		background: transparent;
		border: 1px solid var(--ln2);
		border-radius: 8px;
	}
	:global(.dark) .date {
		color-scheme: dark;
	}
	.phone-only,
	.phone-seg {
		display: none;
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
	.note.amb {
		background: var(--ambt);
	}
	.note.amb > :global(svg) {
		color: var(--amb);
	}
	.note.red {
		background: var(--redt);
	}
	.note.red > :global(svg) {
		color: var(--red);
	}
	.changed .row {
		margin-left: auto;
	}

	.c2,
	.bot {
		display: grid;
		grid-template-columns: 1fr 1fr;
		gap: 20px;
		margin-top: 16px;
	}
	.bot {
		margin-top: 22px;
	}
	.title {
		display: flex;
		align-items: center;
		height: 38px;
	}
	.im {
		display: block;
		width: 100%;
		aspect-ratio: 1280 / 548;
		border-radius: 10px;
	}
	.slot {
		display: flex;
		flex-direction: column;
		justify-content: center;
		gap: 8px;
		aspect-ratio: 1280 / 548;
		padding: 20px 22px;
		border-radius: 10px;
		overflow-y: auto;
		overflow-wrap: anywhere;
	}
	.er {
		display: grid;
		gap: 10px;
		justify-items: start;
		margin-top: 16px;
		padding: 20px 22px;
	}
	.under-field {
		margin-top: 12px;
	}

	.from {
		margin-bottom: 6px;
	}
	.dr {
		display: grid;
		grid-template-columns: 132px 1fr;
		align-items: center;
		gap: 14px;
		width: 100%;
		padding: 9px;
		text-align: left;
		border: 2px solid transparent;
		border-radius: 10px;
	}
	.dr:hover {
		background: var(--btn);
	}
	.dr.on {
		background: var(--sf);
		border-color: var(--ink);
	}
	.dr img {
		display: block;
		width: 132px;
		aspect-ratio: 1280 / 548;
		border-radius: 6px;
	}
	.dr small {
		display: -webkit-box;
		overflow: hidden;
		-webkit-box-orient: vertical;
		-webkit-line-clamp: 2;
		line-clamp: 2;
		overflow-wrap: anywhere;
	}
	.dialog-text {
		margin: 10px 0 0;
	}
	.dialog-text + label {
		margin-top: 16px;
	}
	.hint {
		margin-top: 6px;
	}

	@media (max-width: 760px) {
		.on-wide,
		.wide {
			display: none;
		}
		.phone-only {
			display: block;
		}
		.head {
			display: block;
		}
		.another {
			margin-top: 20px;
		}
		.date {
			display: block;
			width: 100%;
			height: 44px;
			margin-top: 6px;
			font-size: 16px;
		}
		.phone-seg {
			display: flex;
			margin-top: 12px;
		}
		.phone-seg button {
			flex: 1;
			padding: 9px 0;
		}
		/* One image at a time, in the same place. */
		.c2,
		.bot {
			grid-template-columns: minmax(0, 1fr);
			margin-top: 12px;
		}
		.bot {
			margin-top: 14px;
		}
		.c2:not(.single) .title,
		.c2.single .right,
		[data-view='live'] .c2:not(.single) .right,
		[data-view='draft'] .c2:not(.single) .left,
		[data-view='changes'] .c2:not(.single) .left {
			display: none;
		}
		.slot {
			aspect-ratio: auto;
			min-height: calc((100vw - 32px) * 548 / 1280);
		}
		.under {
			margin-top: 8px;
			font-size: 14px;
			color: var(--mut);
		}
		.fld {
			font-size: 16px; /* smaller text makes iOS zoom in */
		}
		.full {
			width: 100%;
		}
		.phone-actions {
			display: flex;
			flex-flow: row-reverse wrap;
			gap: 10px 8px;
		}
		.phone-actions :global(.btn) {
			flex: 1;
			order: 1;
		}
		.phone-actions :global(.pri) {
			flex: 1 0 100%;
			order: 0;
		}
		.changed {
			display: grid;
			grid-template-columns: auto 1fr;
			align-items: start;
		}
		.changed .row {
			grid-column: 1 / -1;
			margin-left: 0;
		}
	}
</style>
