<script lang="ts">
	import { onMount, type Snippet } from 'svelte';
	import { page } from '$app/stores';
	import Icon from '$lib/components/admin/Icon.svelte';
	import { signInExpired } from '$lib/services/adminApi';
	import { easternTime, jobText } from '$lib/services/heroView';
	import { strip } from '$lib/services/rerunView';
	import { checkedAt, queue, runningJobs, watchJobs } from '$lib/stores/adminStatus';
	import '$lib/components/admin/admin.css';

	let { children }: { children: Snippet } = $props();

	const screens = [
		{ href: '/admin', label: 'Today' },
		{ href: '/admin/days', label: 'Days' },
		{ href: '/admin/sources', label: 'Sources' },
		{ href: '/admin/activity', label: 'Activity' },
		{ href: '/admin/system', label: 'System' }
	];
	const path = $derived($page.url.pathname.replace(/\/$/, ''));
	/** A hero and a review belong to a day. */
	const current = $derived(
		['/admin/hero', '/admin/review'].includes(path) ? '/admin/days' : path
	);
	const here = $derived($page.url.pathname + $page.url.search);
	const unread = $derived($runningJobs === null || $queue === null);
	const reruns = $derived(strip($queue ?? []));

	onMount(watchJobs);
</script>

{#snippet links()}
	{#each screens as screen (screen.href)}
		<a
			href={screen.href}
			class:on={current === screen.href}
			aria-current={current === screen.href ? 'page' : undefined}>{screen.label}</a
		>
	{/each}
{/snippet}

<div class="adm">
	<header class="top">
		<a class="brand" href="/admin">
			<img src="/assets/logo.webp" alt="" width="34" height="34" />AI News admin
		</a>
		<nav class="nav" aria-label="Admin">{@render links()}</nav>
		{#if $checkedAt}<small>Checked {easternTime($checkedAt)} ET</small>{/if}
	</header>

	{#if !$signInExpired && (unread || $runningJobs?.length || reruns.length)}
		<div class="strip" role="status">
			{#if unread}
				<div><Icon name="warning" /><span>Running work could not be read</span></div>
			{/if}
			{#each reruns as entry (entry.key)}
				<div>
					<Icon name={entry.icon} />
					<span><b>{entry.title}</b> <span class="wide">{entry.text}</span></span>
					{#if entry.href !== here}<a class="lnk" href={entry.href}>{entry.link}</a>{/if}
				</div>
			{/each}
			{#each $runningJobs ?? [] as job (`${job.action} ${job.target}`)}
				{@const work = jobText(job)}
				<div>
					<Icon name="spinner" />
					<b>{work.text}</b>
					{#if work.href && work.href !== here}<a class="lnk" href={work.href}>Show</a>{/if}
				</div>
			{/each}
		</div>
	{/if}

	{#if $signInExpired}
		<div class="screen" role="alert">
			<section class="box out">
				<h1>Your sign-in expired</h1>
				<p>Sign in again to continue. You will come back to this page.</p>
				<!-- Loading the page itself is what makes Access show its sign-in. -->
				<button class="btn pri" onclick={() => location.reload()}>Sign in</button>
			</section>
		</div>
	{:else}
		{@render children()}
	{/if}

	<nav class="tabs" aria-label="Admin">{@render links()}</nav>
</div>

<style>
	.top {
		display: flex;
		align-items: center;
		gap: 36px;
		height: 60px;
		padding: 0 28px;
		color: #fff;
		background: #1a1a1a;
	}
	:global(.dark) .top {
		background: #0d0d0d;
	}
	.brand {
		display: flex;
		align-items: center;
		gap: 10px;
		font-size: 16px;
		font-weight: 700;
		white-space: nowrap;
	}
	.brand img {
		border-radius: 50%;
		background: #fff;
	}
	.nav {
		display: flex;
		gap: 4px;
	}
	.nav :global(a) {
		padding: 7px 14px;
		border-radius: 8px;
		font-weight: 500;
		color: #d4d4d4;
	}
	.nav :global(a.on) {
		font-weight: 600;
		color: #fff;
		background: #404040;
	}
	.top small {
		margin-left: auto;
		font-size: 13px;
		color: #d4d4d4;
		white-space: nowrap;
	}
	.strip {
		display: grid;
		gap: 6px;
		padding: 9px 28px;
		font-size: 14px;
		color: #fff;
		background: #303030;
	}
	.strip div {
		display: flex;
		align-items: center;
		gap: 12px;
	}
	.strip a {
		margin-left: auto;
	}
	.out {
		padding: 24px 26px;
	}
	.out p {
		margin: 6px 0 16px;
	}
	.tabs {
		display: none;
	}

	@media (max-width: 760px) {
		.top {
			gap: 10px;
			height: 54px;
			padding: 0 16px;
		}
		.nav,
		.strip .wide {
			display: none;
		}
		.strip {
			padding: 9px 16px;
			font-size: 13px;
		}
		.tabs {
			position: fixed;
			inset: auto 0 0;
			z-index: 20;
			display: grid;
			grid-auto-columns: 1fr;
			grid-auto-flow: column;
			height: 60px;
			background: #1a1a1a;
		}
		.tabs :global(a) {
			display: grid;
			place-items: center;
			font-size: 13px;
			font-weight: 500;
			color: #d4d4d4;
		}
		.tabs :global(a.on) {
			font-weight: 700;
			color: #fff;
		}
	}
</style>
