<script module lang="ts">
	const paths = {
		external: 'M14 4h6v6M20 4l-9 9M18 14v6H4V6h6',
		failed: 'm9 9 6 6m0-6-6 6',
		spinner: 'M12 3a9 9 0 1 0 9 9',
		check: 'm5 12.5 4.5 4.5L19 7.5',
		clock: 'M12 7v5l3 2',
		warning: 'M12 7v6M12 16.5v.5'
	};
	const circled = ['failed', 'clock', 'warning'];
</script>

<script lang="ts">
	let { name, size = 16 }: { name: keyof typeof paths; size?: number } = $props();
</script>

<svg
	width={size}
	height={size}
	viewBox="0 0 24 24"
	fill="none"
	stroke="currentColor"
	stroke-width="2"
	stroke-linecap="round"
	stroke-linejoin="round"
	aria-hidden="true"
	class:spin={name === 'spinner'}
>
	{#if circled.includes(name)}<circle cx="12" cy="12" r="9" />{/if}
	<path d={paths[name]} />
</svg>
