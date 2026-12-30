<!-- One report: its state, its hero and what each source brought. -->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import Icon from '$lib/components/admin/Icon.svelte';
	import { dayTitle, headline, phoneTitle, publishedText } from '$lib/services/reportView';
	import { longDate } from '$lib/services/heroView';
	import type { ReportDay, SourcePart, SourceStatus } from '$lib/types/admin';

	let {
		day,
		notice,
		actions,
		progress,
		links = false
	}: {
		day: ReportDay;
		notice?: Snippet;
		/** More buttons beside the title. */
		actions?: Snippet;
		/** Between the title and the hero. */
		progress?: Snippet;
		links?: boolean;
	} = $props();

	const state = $derived(headline(day));
	const parts = $derived(day.categories.flatMap((category) => category.parts));
	/** A phone has room for the four big ones, and for any other with a problem. */
	const short = $derived(
		parts.filter((p) => !['bluesky', 'mastodon'].includes(p.name) || wrong(p.status))
	);

	const wrong = (status: SourceStatus) => status !== 'ok' && status !== 'expected';
	const tone = (status: SourceStatus) =>
		status === 'failed' || status === 'low' ? 'bad' : wrong(status) ? 'low' : 'ok';
	const icon = (status: SourceStatus) =>
		({ failed: 'failed', low: 'failed', cut_short: 'alert', unknown: 'alert' })[status as string] as
			| 'failed'
			| 'alert'
			| undefined;
	const words: Record<SourceStatus, string> = {
		ok: 'came in',
		expected: 'came in, with an expected gap',
		cut_short: 'cut short',
		low: 'far below usual',
		failed: 'failed',
		unknown: 'unknown'
	};
	const number = (count: number | null) => count?.toLocaleString('en-US') ?? 'Unknown';
	const name = (part: SourcePart) =>
		({ news: 'News', research: 'Research', reddit: 'Reddit' })[part.name] ?? part.label;
</script>

{#snippet line(part: SourcePart, label: string)}
	<div class="row sp ln">
		<span class="row {tone(part.status)}">
			<Icon name={icon(part.status) ?? 'ok'} />
			<span class="sr-only">{words[part.status]}:</span>
			{#if links}
				<a class="ink" href="/admin/sources?source={part.name}&date={day.date}">{label}</a>
			{:else}
				<span class="ink">{label}</span>
			{/if}
		</span>
		<b>{number(part.count)}</b>
	</div>
{/snippet}

<header class="head row sp">
	<div>
		<h1>
			<span class="wide">{dayTitle(day.date)}</span>
			<span class="phone">{phoneTitle(day.date)}</span>
		</h1>
		<p class="state">
			<b class="row {state.tone === 'none' ? '' : state.tone}"><Icon name={state.icon} />{state.text}</b>
			<span class="s">{publishedText(day)}</span>
		</p>
		{@render notice?.()}
	</div>
	<div class="row buttons" class:keep={links}>
		{#if links && day.replay_url}
			<a class="btn" href={day.replay_url} target="_blank" rel="noopener">
				Replay <Icon name="external" size={14} />
			</a>
		{/if}
		<a class="btn" href={day.page_url} target="_blank" rel="noopener">
			See the page <Icon name="external" size={14} />
		</a>
		{@render actions?.()}
	</div>
</header>

{@render progress?.()}

<div class="hero">
	{#if day.hero_url}
		<!-- The size only reserves the space. The whole image is always shown. -->
		<img src={day.hero_url} width="1280" height="548" alt="Hero for {longDate(day.date)}" />
	{:else}
		<p class="box none">This report has no hero.</p>
	{/if}
	<a class="btn" href="/admin/hero?date={day.date}"><Icon name="pencil" />Edit hero</a>
</div>

<div class="parts box">
	{#each day.categories as category (category.name)}
		<section
			class:fail={tone(category.status) === 'bad'}
			class:warn={tone(category.status) === 'low'}
		>
			<div class="row sp">
				<h2>{category.label}</h2>
				{#if category.usual !== null}<span class="s">usual {number(category.usual)}</span>{/if}
			</div>
			<p class="big">{number(category.count)}</p>
			{#each category.parts as part (part.name)}{@render line(part, part.label)}{/each}
			{#each category.parts as part (part.name)}
				{#if part.reasons.length}<p class="why">{part.reasons.join(' ')}</p>{/if}
				{#each part.notes as note}<p class="why s">{note}</p>{/each}
			{/each}
		</section>
	{/each}
</div>

<div class="short box">
	{#each short as part (part.name)}
		{@render line(part, name(part))}
		{#if links && part.reasons.length}<p class="s">{part.reasons.join(' ')}</p>{/if}
	{/each}
</div>

<style>
	.state {
		display: flex;
		flex-wrap: wrap;
		align-items: center;
		gap: 0 8px;
		margin-top: 3px;
	}
	.phone,
	.short {
		display: none;
	}
	.hero {
		position: relative;
		margin-top: 14px;
	}
	.hero img {
		display: block;
		width: 100%;
		height: auto;
		border-radius: 12px;
	}
	.hero .none {
		padding: 60px 20px;
		text-align: center;
	}
	.hero .btn {
		position: absolute;
		right: 14px;
		bottom: 14px;
		color: #171717;
		background: #fff;
	}
	.parts {
		display: grid;
		grid-template-columns: 1fr 1fr 1.35fr 1fr;
		margin-top: 14px;
		overflow: hidden;
	}
	.parts section {
		padding: 15px 18px;
		border-right: 1px solid var(--ln);
	}
	.parts section:last-child {
		border: 0;
	}
	.fail {
		background: var(--redt);
	}
	.warn {
		background: var(--ambt);
	}
	.big {
		margin: 2px 0 6px;
		font-size: 26px;
		font-weight: 700;
		letter-spacing: -0.02em;
	}
	.ln {
		padding: 4px 0;
		font-size: 14px;
	}
	.ink {
		color: var(--ink);
	}
	a.ink:hover {
		text-decoration: underline;
	}
	.why {
		margin-top: 8px;
		font-size: 14px;
	}

	@media (max-width: 760px) {
		.wide,
		.parts,
		.buttons:not(.keep) {
			display: none;
		}
		.head {
			flex-wrap: wrap;
		}
		.buttons {
			flex-wrap: wrap;
			width: 100%;
			margin-top: 6px;
		}
		.buttons > :global(.btn) {
			flex: 1;
		}
		/* On Today, what needs attention comes between the state and the hero. */
		.hero,
		.short {
			order: 2;
		}
		.phone {
			display: inline;
		}
		.short {
			display: block;
			margin-top: 14px;
			padding: 4px 14px;
		}
		.state b,
		.state .s {
			width: 100%;
		}
		.hero img {
			border-radius: 10px;
		}
		.hero .btn {
			position: static;
			width: 100%;
			margin-top: 10px;
			color: var(--ink);
			background: var(--btn);
		}
	}
</style>
