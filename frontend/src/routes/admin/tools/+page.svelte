<!-- Only until the System screen has these three. -->
<script lang="ts">
	import ActionPanel from '$lib/components/admin/ActionPanel.svelte';
</script>

<svelte:head>
	<title>Site and panel actions · AI News admin</title>
	<meta name="robots" content="noindex, nofollow" />
</svelte:head>

<!-- pb-24: the bottom tabs cover the end of the page on a phone. -->
<div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8 pt-8 pb-24 md:pb-8">
	<ActionPanel />
</div>
