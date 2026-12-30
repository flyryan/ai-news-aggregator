<script module lang="ts">
	const paths = {
		external: 'M14 4h6v6M20 4l-9 9M18 14v6H4V6h6',
		failed: 'm9 9 6 6m0-6-6 6',
		spinner: 'M12 3a9 9 0 1 0 9 9',
		check: 'm5 12.5 4.5 4.5L19 7.5',
		clock: 'M12 7v5l3 2',
		warning: 'M12 7v6M12 16.5v.5',
		ok: 'm8 12.5 2.7 2.7L16 9.5',
		alert: 'M12 4 2.8 20h18.4zM12 10v4.5M12 17.3v.1',
		pencil: 'm4 20 1-4L16.5 4.5l3 3L8 19z',
		refresh: 'M20 5v5h-5M19.5 10A8 8 0 1 0 20 14',
		eye: 'M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12zM12 9.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z'
	};
	const circled = ['failed', 'clock', 'warning', 'ok'];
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
