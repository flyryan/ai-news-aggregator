<!-- Where a piece of work is, from its first step to its last. -->
<script lang="ts">
	import Icon from '$lib/components/admin/Icon.svelte';
	import type { Step } from '$lib/services/heroView';

	let { steps, label }: { steps: Step[]; label: string } = $props();
	const icons = { done: 'check', now: 'spinner', next: 'clock' } as const;
	const words = { done: 'Done', now: 'Now', next: 'Next' };
</script>

<ol class="box" role="status" aria-label={label} style="--steps: {steps.length}">
	{#each steps as step (step.name)}
		<li class={step.state}>
			<span class={step.state === 'done' ? 'ok' : ''}><Icon name={icons[step.state]} /></span>
			<div>
				<span class="sr-only">{words[step.state]}:</span>
				<b>{step.name}</b><br />
				<small>{step.note}</small>
			</div>
		</li>
	{/each}
</ol>

<style>
	ol {
		display: grid;
		grid-template-columns: repeat(var(--steps), 1fr);
		gap: 14px;
		margin-top: 14px;
		padding: 16px 20px;
	}
	li {
		display: flex;
		gap: 12px;
	}
	li > span {
		padding-top: 3px;
	}
	.now > span {
		color: #3857e4;
	}
	:global(.dark) .now > span {
		color: #8fa2ff;
	}
	.next b,
	.next > span {
		color: var(--mut);
	}

	@media (max-width: 760px) {
		ol {
			grid-template-columns: 1fr;
		}
	}
</style>
