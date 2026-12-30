<script lang="ts">
	import { page } from '$app/stores';
	import DayList from '$lib/components/admin/DayList.svelte';
	import DayScreen from '$lib/components/admin/DayScreen.svelte';

	const date = $derived($page.url.searchParams.get('date'));
	const problems = $derived($page.url.searchParams.get('show') === 'problems');
</script>

<svelte:head>
	<title>Days · AI News admin</title>
	<meta name="robots" content="noindex, nofollow" />
</svelte:head>

{#if date}
	{#key date}<DayScreen {date} />{/key}
{:else}
	{#key problems}<DayList {problems} />{/key}
{/if}
