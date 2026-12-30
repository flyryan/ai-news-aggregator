<!-- The newest days, each with its picture and how it went. -->
<script lang="ts">
	import { recentDate, recentState } from '$lib/services/reportView';
	import type { DayRow } from '$lib/types/admin';

	let { days }: { days: DayRow[] } = $props();
</script>

{#each days as row (row.date)}
	{@const state = recentState(row)}
	<svelte:element
		this={row.state === 'live' ? 'a' : 'div'}
		class="d"
		href={row.state === 'live' ? `/admin/days?date=${row.date}` : undefined}
	>
		{#if row.hero_url}<img src={row.hero_url} alt="" loading="lazy" />{:else}<i></i>{/if}
		<span>
			<b>{recentDate(row.date)}</b><br />
			<small class="tone {state.tone}">{state.text}</small>
		</span>
		<span class="s">{row.items?.toLocaleString('en-US') ?? ''}</span>
	</svelte:element>
{:else}
	<p class="s">There are no earlier reports.</p>
{/each}
<p class="all"><a class="lnk" href="/admin/days">All days</a></p>

<style>
	.d {
		display: grid;
		grid-template-columns: 56px 1fr auto;
		align-items: center;
		gap: 10px;
		padding: 5px 0;
		line-height: 1.35;
	}
	.d img,
	.d i {
		width: 56px;
		height: 24px;
		object-fit: cover;
		border-radius: 4px;
	}
	.d i {
		border: 1px dashed #8a8a8a;
	}
	a.d:hover b {
		text-decoration: underline;
	}
	/* After .screen small, which is grey. */
	.d .tone.ok {
		color: var(--grn);
	}
	.d .tone.low {
		color: var(--amb);
	}
	.d .tone.bad {
		color: var(--red);
	}
	.all {
		margin-top: 8px;
	}
</style>
