<!-- What one run did. For a failed one also why, and the end of its log. -->
<script lang="ts">
	import { onMount } from 'svelte';
	import Block from '$lib/components/admin/Block.svelte';
	import Icon from '$lib/components/admin/Icon.svelte';
	import { stepText } from '$lib/services/activityView';
	import { getRunDetails } from '$lib/services/adminApi';
	import { Loader, keepFresh } from '$lib/services/loader.svelte';
	import type { ActivityRun } from '$lib/types/admin';

	let { run }: { run: ActivityRun } = $props();

	const details = new Loader(() => getRunDetails(run.id));

	/** The end of a log is the part that says what happened. */
	const toEnd = (node: HTMLElement) => {
		node.scrollTop = node.scrollHeight;
	};

	onMount(() => {
		details.load();
		return keepFresh(details);
	});
</script>

<div class="details">
	<Block loader={details} what="This run">
		{#snippet children(it)}
			{#if it.reason}<p class="bad">{it.reason}</p>{/if}
			<p class="row wrap links">
				<a class="lnk" href={it.href} target="_blank" rel="noopener">
					{it.reason ? 'Open the failed step in GitHub' : 'Open in GitHub'}
				</a>
				{#if run.date}
					<a class="lnk" href="/admin/days?date={run.date}">Show this day</a>
				{/if}
				{#if run.result === 'published' || run.result === 'live'}
					<a class="lnk" href="/replay?date={run.date}">Replay</a>
				{/if}
			</p>
			{#each it.jobs as job (job.id)}
				{#if it.jobs.length > 1}<h3>{job.name}</h3>{/if}
				{#if job.steps.length}
					<ol>
						{#each job.steps as step}
							{@const text = stepText(step)}
							<li>
								<span class="row {text.tone}"><Icon name={text.icon} /></span>
								<span>{step.name}<span class="sr-only">: {text.word}</span></span>
								<small>{text.word === 'Done' ? text.time : `${text.word}${text.time ? `, ${text.time}` : ''}`}</small>
							</li>
						{/each}
					</ol>
				{:else}
					<p class="s">GitHub lists no steps yet.</p>
				{/if}
			{:else}
				<p class="s">GitHub lists no steps yet.</p>
			{/each}
			{#if it.log?.length}
				<h3 id="log-{run.id}">End of the log</h3>
				<!-- svelte-ignore a11y_no_noninteractive_tabindex (so that a keyboard can scroll it) -->
				<pre role="region" aria-labelledby="log-{run.id}" tabindex="0" use:toEnd>{it.log.join('\n')}</pre>
			{:else if it.log}
				<p class="s">The log of the failed step is empty.</p>
			{:else if it.log_error}
				<p class="s">The log could not be read. {it.log_error}</p>
			{/if}
		{/snippet}
	</Block>
</div>

<style>
	.details {
		/* A long line of the log must not widen the table around it. */
		contain: inline-size;
		padding: 4px 14px 16px;
		white-space: normal;
		color: var(--ink);
	}
	.links {
		gap: 4px 18px;
		margin: 6px 0 10px;
	}
	h3 {
		margin: 12px 0 6px;
		font-size: 14px;
		font-weight: 600;
	}
	ol {
		columns: 2;
		column-gap: 28px;
	}
	li {
		display: grid;
		grid-template-columns: 16px 1fr auto;
		gap: 9px;
		align-items: center;
		padding: 3px 0;
		font-size: 14px;
		break-inside: avoid;
	}
	pre {
		max-height: 320px;
		padding: 12px 14px;
		overflow: auto;
		white-space: pre-wrap;
		overflow-wrap: anywhere;
		font-size: 12.5px;
		line-height: 1.5;
		background: var(--bg);
		border: 1px solid var(--ln);
		border-radius: 8px;
	}

	@media (max-width: 760px) {
		.details {
			padding: 4px 0 12px;
		}
		ol {
			columns: 1;
		}
	}
</style>
