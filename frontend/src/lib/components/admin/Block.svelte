<script lang="ts" generics="T">
	import type { Snippet } from 'svelte';
	import { easternTime } from '$lib/services/heroView';
	import type { Loader } from '$lib/services/loader.svelte';

	/** `what` completes "… could not be loaded". */
	let { loader, what, children }: { loader: Loader<T>; what: string; children: Snippet<[T]> } =
		$props();
</script>

{#if loader.error}
	<div class="problem row wrap" role="alert">
		{#if loader.data !== null && loader.readAt}
			<span>Last updated {easternTime(loader.readAt)}. Couldn't refresh.</span>
		{:else}
			<span><b>{what} could not be loaded.</b> {loader.error}</span>
		{/if}
		<button class="btn" onclick={loader.load}>Retry</button>
	</div>
{/if}
{#if loader.data !== null}
	{@render children(loader.data)}
{:else if !loader.error}
	<p class="s" role="status">Loading…</p>
{/if}

<style>
	.problem {
		justify-content: space-between;
		margin-bottom: 14px;
		padding: 10px 14px;
		font-size: 14px;
		background: var(--ambt);
		border-radius: 8px;
	}
</style>
