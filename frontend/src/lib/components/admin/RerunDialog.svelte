<!-- What a re-run does and costs, before it is asked for. -->
<script lang="ts">
	import { goto } from '$app/navigation';
	import Block from '$lib/components/admin/Block.svelte';
	import { askForRerun, getRerunOffer } from '$lib/services/adminApi';
	import { longDate } from '$lib/services/heroView';
	import { Loader } from '$lib/services/loader.svelte';
	import { costLine, redditLine, thinRedditLine, waitLine } from '$lib/services/rerunView';
	import { refreshJobs } from '$lib/stores/adminStatus';

	let { date }: { date: string } = $props();

	const title = $props.id();
	const offer = new Loader(() => getRerunOffer(date));
	let dialog = $state<HTMLDialogElement>();
	let busy = $state(false);
	let problem = $state<string | null>(null);

	export function open() {
		problem = null;
		dialog?.showModal();
		offer.restart();
	}

	async function start() {
		busy = true;
		problem = null;
		try {
			await askForRerun(date);
			dialog?.close();
			await refreshJobs();
			await goto(`/admin/days?date=${date}`);
		} catch (e) {
			problem = e instanceof Error ? e.message : 'The re-run could not be added.';
		} finally {
			busy = false;
		}
	}
</script>

<dialog bind:this={dialog} aria-labelledby={title}>
	<h1 id={title}>Re-run {longDate(date)}?</h1>
	<div class="body">
		<Block loader={offer} what="What it costs and what is ahead of it">
			{#snippet children(data)}
				{@const wait = waitLine(data)}
				{@const thin = thinRedditLine(date)}
				<ul>
					<li>Every source is collected again, and a new hero is made.</li>
					<li>
						You review the new report before it goes live.
						{data.live ? 'The current one stays up until then.' : 'This date has no report until then.'}
					</li>
					<li>{costLine(data.costs)}</li>
					<li>{redditLine(data.reddit)}</li>
					{#if thin}<li>{thin}</li>{/if}
					{#if wait}<li>{wait}</li>{/if}
				</ul>
			{/snippet}
		</Block>
	</div>
	{#if problem}<p class="bad problem" role="alert">{problem}</p>{/if}
	<div class="row end">
		<button class="btn" onclick={() => dialog?.close()}>Cancel</button>
		<button class="btn pri" disabled={busy || !offer.data} onclick={start}>
			{offer.data && waitLine(offer.data) ? 'Add to queue' : 'Start re-run'}
		</button>
	</div>
</dialog>

<style>
	.body {
		margin-top: 12px;
	}
	.problem {
		margin-top: 12px;
	}
</style>
