<!-- One job of the host: what it prints while it runs, and how it ended. -->
<script lang="ts">
	import { onMount } from 'svelte';
	import { whenText } from '$lib/services/activityView';
	import { getJob } from '$lib/services/adminApi';
	import { elapsed } from '$lib/services/heroView';
	import { Loader } from '$lib/services/loader.svelte';
	import { jobLine } from '$lib/services/systemView';
	import { RUNNING_MS } from '$lib/stores/adminStatus';
	import type { HostJob } from '$lib/types/admin';
	import Icon from './Icon.svelte';

	/** `onend` is called once, when a job that was seen running has ended. */
	let { job, onend }: { job: HostJob & { id: number }; onend: (job: HostJob) => void } = $props();

	const detail = new Loader(() => getJob(job.id));
	const it = $derived(detail.data ?? job);
	const said = $derived(jobLine(it));
	const output = $derived(detail.data?.output ?? []);
	/** During an update the panel stops answering for a moment. */
	const away = $derived(!!detail.error && it.state === 'running');
	/** The output of a job that ended is there for whoever wants it. */
	let open = $state(false);
	let now = $state(Date.now());
	const seconds = $derived(
		it.started_at
			? Math.max(0, Math.floor(((it.finished_at ? Date.parse(it.finished_at) : now) - Date.parse(it.started_at)) / 1000))
			: null
	);

	const follow = (node: HTMLElement, _lines: string[]) => {
		const toEnd = () => {
			node.scrollTop = node.scrollHeight;
		};
		toEnd();
		return { update: toEnd };
	};

	onMount(() => {
		let timer: ReturnType<typeof setTimeout>;
		let gone = false;
		const running = job.state === 'running';
		const read = async () => {
			await detail.load();
			if (gone) return;
			if (it.state === 'running') timer = setTimeout(read, RUNNING_MS);
			else if (running) onend(it);
		};
		read();
		const clock = setInterval(() => (now = Date.now()), 1000);
		return () => {
			gone = true;
			clearTimeout(timer);
			clearInterval(clock);
		};
	});
</script>

<div class="job">
	<div class="row sp head">
		<span class="row" role="status">
			<span class="row {said.tone}"><Icon name={said.icon} /></span><b>{said.title}</b>
		</span>
		<small>
			{it.started_at ? whenText(it.started_at) : ''}{seconds === null ? '' : `, ${elapsed(seconds)}`}
		</small>
	</div>
	{#if away}
		<p>The panel does not answer right now. This page reconnects by itself.</p>
	{:else if said.text}
		<p class:bad={it.state === 'failed'}>{said.text}</p>
	{/if}
	{#if output.length && (it.state === 'running' || open)}
		<!-- svelte-ignore a11y_no_noninteractive_tabindex (so that a keyboard can scroll it) -->
		<pre role="region" aria-label="Output of job {it.id}" tabindex="0" use:follow={output}>{output.join('\n')}</pre>
	{:else if it.state === 'running' && detail.data}
		<p>It printed nothing yet.</p>
	{/if}
	{#if it.state !== 'running'}
		{#if output.length}
			<button class="lnk" aria-expanded={open} onclick={() => (open = !open)}>
				{open ? 'Hide the output' : 'Show the output'}
			</button>
		{:else if detail.data}
			<p>The host kept no output of it.</p>
		{/if}
	{/if}
</div>

<style>
	.job {
		/* A long line of the output must not widen the card. */
		contain: inline-size;
		padding: 11px 0;
		border-top: 1px solid var(--ln);
	}
	.head small {
		white-space: nowrap;
	}
	p {
		margin-top: 2px;
		font-size: 14px;
		color: var(--mut);
		overflow-wrap: anywhere;
	}
	p.bad {
		color: var(--red);
	}
	pre {
		max-height: 260px;
		margin: 8px 0;
		padding: 10px 12px;
		overflow: auto;
		white-space: pre-wrap;
		overflow-wrap: anywhere;
		font-size: 12.5px;
		line-height: 1.5;
		background: var(--bg);
		border: 1px solid var(--ln);
		border-radius: 8px;
	}
	.lnk {
		margin-top: 4px;
	}

	@media (max-width: 760px) {
		.lnk {
			height: 44px;
		}
	}
</style>
