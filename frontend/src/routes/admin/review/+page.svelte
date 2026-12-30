<script lang="ts">
	import { page } from '$app/stores';
	import ReviewScreen from '$lib/components/admin/ReviewScreen.svelte';

	const id = $derived(Number($page.url.searchParams.get('id')));
</script>

<svelte:head>
	<title>Review · AI News admin</title>
	<meta name="robots" content="noindex, nofollow" />
</svelte:head>

{#if Number.isInteger(id) && id > 0}
	{#key id}<ReviewScreen {id} />{/key}
{:else}
	<div class="screen">
		<h1>Nothing to review</h1>
		<p>This address does not name a re-run. <a class="lnk" href="/admin/days">All days</a></p>
	</div>
{/if}
