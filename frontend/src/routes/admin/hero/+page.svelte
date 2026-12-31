<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import HeroEditor from '$lib/components/admin/HeroEditor.svelte';
	import { getDays } from '$lib/services/adminApi';

	const date = $derived($page.url.searchParams.get('date'));
	/** The re-run whose new report the hero is for. */
	const review = $derived($page.url.searchParams.get('review'));
	let problem = $state<string | null>(null);

	async function openLatest() {
		problem = null;
		try {
			const newest = (await getDays(false)).days.find((day) => day.state === 'live');
			if (newest) await goto(`/admin/hero?date=${newest.date}`, { replaceState: true });
			else problem = 'There is no published report yet, so there is no hero to edit.';
		} catch (e) {
			problem = e instanceof Error ? e.message : 'The latest report could not be found.';
		}
	}

	// Without a date: the newest report.
	$effect(() => {
		if (!date) openLatest();
	});
</script>

<svelte:head>
	<title>Hero · AI News admin</title>
	<meta name="robots" content="noindex, nofollow" />
</svelte:head>

{#if date}
	{#key `${date} ${review}`}<HeroEditor {date} {review} />{/key}
{:else}
	<div class="screen">
		<h1>Hero</h1>
		{#if problem}
			<p role="alert" style="margin: 8px 0 14px">{problem}</p>
			<button class="btn" onclick={openLatest}>Retry</button>
		{:else}
			<p class="s" role="status">Loading…</p>
		{/if}
	</div>
{/if}
