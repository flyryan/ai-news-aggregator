<script lang="ts">
	/**
	 * Promotion for AATF's 2026 AI Year in Review (https://2026.aatf.ai).
	 * The home page gets the full banner; every other page, and the home page
	 * once a reader has shrunk it, gets the slim bar. See yearInReview.ts for when.
	 *
	 * The picture is alive: Skunky breathes and blinks, and fireworks in the window
	 * light the room (yearInReviewScene, made by the film's team). The still picture
	 * stays underneath and shows whenever that can't run or isn't wanted.
	 */
	import { onMount, tick } from 'svelte';
	import { page } from '$app/stores';
	import { availableDates } from '$lib/stores/dateStore';
	import still from '$lib/assets/year-in-review-still.webp?inline';
	import {
		FILM_URL,
		MONTHS,
		PLAY_URL,
		clock,
		promotionIsOn,
		savedPlace,
		watched,
		type Place
	} from '$lib/services/yearInReview';
	import type { LiveScene, SceneName } from '$lib/yearInReviewScene/scene';

	const ART = '/assets/year-in-review-2026';
	const SHRUNK_KEY = 'year-in-review-2026-shrunk';

	let shrunk = false;
	let moving = false; // whether anything may move: not when the reader prefers less motion
	let live = false; // whether the moving scene has taken over from the still picture
	let width: 'phone' | 'tablet' | 'desktop' = 'desktop';
	let video: HTMLVideoElement | undefined;
	let slimLink: HTMLAnchorElement | undefined;
	let place: Place = null; // where this visitor left off in the film

	onMount(() => {
		try {
			shrunk = localStorage.getItem(SHRUNK_KEY) === '1';
		} catch {
			// Storage can be blocked; the banner then shows in full each time.
		}
		moving = !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
		readPlace();

		// The same steps as in the styles below: each width has its own picture.
		const phone = window.matchMedia('(max-width: 767px)');
		const tablet = window.matchMedia('(min-width: 768px) and (max-width: 1099px)');
		const measure = () =>
			(width = phone.matches ? 'phone' : tablet.matches ? 'tablet' : 'desktop');
		measure();
		phone.addEventListener('change', measure);
		tablet.addEventListener('change', measure);
		return () => {
			phone.removeEventListener('change', measure);
			tablet.removeEventListener('change', measure);
		};
	});

	// Also read again when they come back from the film's tab.
	function readPlace() {
		place = savedPlace(document.cookie);
	}

	$: on =
		promotionIsOn($availableDates[0], new Date()) && !$page.url.pathname.startsWith('/admin');
	$: isHome = $page.url.pathname === '/' && !$page.url.searchParams.get('category');
	$: full = isHome && !shrunk;
	$: playUrl = place && !place.done ? `${PLAY_URL}&t=${place.seconds}` : PLAY_URL;

	let scene: SceneName;
	$: scene = full ? (width === 'tablet' ? 'lean' : 'desk') : width === 'phone' ? 'lean' : 'rug';

	// The element is replaced when the banner changes size; play follows `moving`.
	$: if (video) {
		if (moving) video.play().catch(playRefused);
		else video.pause();
	}

	// A browser that refuses to autoplay (battery saver, say) leaves the still
	// picture and an honest Play button. An AbortError only means the element was
	// swapped or paused mid-start.
	function playRefused(e: DOMException) {
		if (e.name === 'NotAllowedError') moving = false;
	}

	/** Runs the moving scene on its canvas, from the first time it may move. */
	function alive(canvas: HTMLCanvasElement, wanted: boolean) {
		let made: LiveScene | undefined;
		let asked = false;
		let gone = false;

		// The still picture comes back, and the clips go on without the scene.
		function fail() {
			made = undefined;
			if (!gone) live = false;
		}
		async function make() {
			asked = true;
			try {
				const { createScene } = await import('$lib/yearInReviewScene/scene');
				if (gone) return;
				const ready = await createScene(canvas, { scene, assetBase: ART, video, onfail: fail });
				if (gone) return ready.destroy();
				made = ready;
				live = true;
				follow();
			} catch {
				fail();
			}
		}
		function follow() {
			if (wanted && !asked) make();
			else if (wanted) made?.play().catch(playRefused);
			else made?.pause();
		}
		follow();
		return {
			update(now: boolean) {
				wanted = now;
				follow();
			},
			destroy() {
				gone = true;
				live = false;
				made?.destroy();
			}
		};
	}

	async function shrink() {
		shrunk = true;
		try {
			localStorage.setItem(SHRUNK_KEY, '1');
		} catch {
			// Not remembered, still shrunk for this visit.
		}
		// The button that had focus is gone; keep keyboard readers in place.
		await tick();
		slimLink?.focus({ preventScroll: true });
	}
</script>

{#snippet title()}
	<p class="title">AATF’s <b>2026</b> AI Year in Review</p>
{/snippet}

{#snippet playIcon()}
	<svg width="17" height="17" viewBox="0 0 24 24" aria-hidden="true">
		<path d="M6 3.9Q6 1.8 8 3L21 10.7Q23 12 21 13.3L8 21Q6 22.2 6 20.1Z" fill="currentColor" />
	</svg>
{/snippet}

{#snippet playLabel()}
	{@render playIcon()}
	{#if !place}
		Play the film
	{:else if place.done}
		Watch it again
	{:else}
		<span>Resume the film <small>{MONTHS[place.month - 1].name} · {clock(place.seconds)}</small></span>
	{/if}
{/snippet}

{#snippet cover()}
	<!-- The whole banner opens the film's page, where it waits for a click. Only
	     the button starts it. The controls sit above this link. -->
	<a class="cover" href={FILM_URL} target="_blank" rel="noopener" aria-label="Open AATF’s 2026 AI Year in Review"
	></a>
{/snippet}

{#snippet clips()}
	<!-- Silent shots from the film, seen through the see-through screen of the TV
	     in the picture on top. Decorative, so hidden from screen readers.
	     The background is a small copy of the poster that comes with the page's
	     code, so the screen is never blank while the poster and clip load. -->
	<video
		bind:this={video}
		style:background-image="url({still})"
		src="{ART}/clips.mp4"
		poster="{ART}/clips.webp"
		preload="none"
		muted
		loop
		playsinline
		disablepictureinpicture
		tabindex="-1"
		aria-hidden="true"
	></video>
{/snippet}

{#snippet moves()}
	{#key scene}
		<canvas use:alive={moving} aria-hidden="true"></canvas>
	{/key}
{/snippet}

{#snippet pauseButton()}
	<button
		type="button"
		class="round pause"
		aria-label={moving ? 'Pause the animation' : 'Play the animation'}
		on:click={() => (moving = !moving)}
	>
		<svg width="14" height="14" viewBox="0 0 24 24" aria-hidden="true">
			<path d={moving ? 'M6 4h4v16H6zM14 4h4v16h-4z' : 'M7 4l13 8-13 8z'} fill="currentColor" />
		</svg>
	</button>
{/snippet}

<svelte:window on:focus={readPlace} on:pageshow={readPlace} />
<svelte:document on:visibilitychange={readPlace} />

{#if on}
	<div class="max-w-7xl w-full mx-auto px-4 sm:px-6 lg:px-8 pt-8">
		{#if full}
			<section class="yir banner" aria-label="AATF’s 2026 AI Year in Review">
				{@render cover()}
				<div class="art">
					<div class="stage" class:live>
						{@render clips()}
						<picture>
							<source
								media="(min-width: 768px) and (max-width: 1099px)"
								srcset="{ART}/lean.webp"
								width="1200"
								height="514"
							/>
							<img src="{ART}/desk.webp" alt="" width="2432" height="608" />
						</picture>
						{@render moves()}
					</div>
					{@render pauseButton()}
					<button type="button" class="round close" aria-label="Shrink this banner" on:click={shrink}>
						<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" aria-hidden="true">
							<path d="M5 5l14 14M19 5L5 19" />
						</svg>
					</button>
				</div>
				<div class="copy">
					{@render title()}
					<p class="line">
						The year in AI as a <span>39-minute</span> animated film,
						<strong>drawn live in your browser by code.</strong>
					</p>
					<a class="play" href={playUrl} target="_blank" rel="noopener">{@render playLabel()}</a>
				</div>
				<ul class="months" aria-label="Start the film at a month">
					{#each MONTHS as month, i}
						<li
							style:--watched={watched(i + 1, place)}
							class:here={place && !place.done && place.month === i + 1}
						>
							<a
								href="{FILM_URL}#t={month.start}"
								target="_blank"
								rel="noopener"
								aria-label="{month.name}: start the film here">{month.short}</a
							>
						</li>
					{/each}
				</ul>
			</section>
		{:else}
			<section class="yir slim" aria-label="AATF’s 2026 AI Year in Review">
				{@render cover()}
				<div class="stage" class:live>
					{@render clips()}
					<picture>
						<source media="(max-width: 767px)" srcset="{ART}/lean.webp" width="1200" height="514" />
						<img src="{ART}/rug.webp" alt="" width="3200" height="400" />
					</picture>
					{@render moves()}
				</div>
				<div class="copy">
					{@render title()}
					<p class="line long">
						The year in AI as a 39-minute animated film,
						<strong>drawn live in your browser by code.</strong>
					</p>
					<p class="line short"><strong>Drawn live in your browser by code</strong></p>
				</div>
				<a bind:this={slimLink} class="play" href={playUrl} target="_blank" rel="noopener">{@render playLabel()}</a>
				{@render pauseButton()}
			</section>
		{/if}
	</div>
{/if}

<style>
	/* The film's own colours. The banner is a night scene in both site themes. */
	.yir {
		--night: #091920;
		--ivory: #fff7e3;
		--honey: #ffd27e;
		position: relative;
		isolation: isolate;
		overflow: hidden;
		border-radius: 1rem;
		background: var(--night);
		color: var(--ivory);
	}
	.yir a:focus-visible,
	.yir button:focus-visible {
		outline-color: var(--honey);
		outline-offset: 3px;
	}

	/* Under the buttons and month links, over everything else. */
	.cover {
		position: absolute;
		inset: 0;
		z-index: 1;
		border-radius: inherit;
	}
	.yir .cover:focus-visible {
		outline-offset: -3px;
	}
	.copy {
		pointer-events: none;
	}

	.title {
		font-weight: 900;
		letter-spacing: -0.03em;
		line-height: 1.04;
		text-wrap: balance;
	}
	.title b,
	.line strong {
		color: var(--honey);
	}
	.title b {
		font-weight: 900;
	}
	.line {
		font-weight: 600;
		line-height: 1.4;
		text-wrap: balance;
	}
	.line strong {
		font-weight: 700;
	}
	.line span {
		white-space: nowrap;
	}

	.play {
		position: relative;
		z-index: 2;
		pointer-events: auto;
		display: inline-flex;
		align-items: center;
		gap: 0.7rem;
		flex: none;
		white-space: nowrap;
		font-weight: 700;
		color: var(--night);
		background: var(--honey);
		border-radius: 999px;
		transition: background 160ms ease;
	}
	.play small {
		display: block;
		font-size: 0.8em;
		font-weight: 600;
		line-height: 1.25;
	}
	.play:has(small) {
		line-height: 1.2;
	}
	.play:hover {
		background: var(--ivory);
	}

	.round {
		position: absolute;
		z-index: 2;
		display: grid;
		place-items: center;
		border-radius: 999px;
		color: var(--ivory);
		background: rgb(9 25 32 / 0.66);
		transition: background 160ms ease;
	}
	.round:hover {
		background: var(--night);
	}

	/* The picture is drawn at a fixed shape inside .stage, so the video sits
	   behind the TV's glass at every size. */
	.stage {
		position: absolute;
	}
	.stage img {
		position: absolute;
		inset: 0;
		width: 100%;
		height: 100%;
		max-width: none;
	}
	.stage canvas {
		position: absolute;
		inset: 0;
		width: 100%;
		height: 100%;
	}
	/* Both have a see-through TV screen, so only one may show. */
	.stage.live img {
		visibility: hidden;
	}
	.stage video {
		position: absolute;
		object-fit: cover;
		max-width: none;
		background: center / cover no-repeat;
	}

	/* ---- The full banner ---- */
	.banner .art {
		position: relative;
		height: 304px;
		overflow: hidden;
	}
	.banner .stage {
		top: 0;
		right: 0;
		height: 100%;
		aspect-ratio: 4 / 1;
	}
	.banner .stage video {
		left: 58.1%;
		top: 34%;
		width: 10.8%;
		height: 38.6%;
		transform: rotate(-1.2deg);
	}
	.banner .art::after {
		content: '';
		position: absolute;
		inset: 0;
		pointer-events: none;
		background: linear-gradient(
			90deg,
			rgb(9 25 32 / 0.82) 0%,
			rgb(9 25 32 / 0.55) 32%,
			rgb(9 25 32 / 0) 56%
		);
	}
	.banner .copy {
		position: absolute;
		z-index: 1;
		top: 0;
		left: 0;
		width: 47%;
		height: 304px;
		padding-left: 2rem;
		display: flex;
		flex-direction: column;
		justify-content: center;
		align-items: flex-start;
		gap: 0.85rem;
	}
	.banner .title {
		font-size: 2.6rem;
		max-width: 21rem;
	}
	.banner .line {
		max-width: 27rem;
	}
	.banner .play {
		font-size: 1.05rem;
		padding: 0.8rem 1.4rem;
		margin-top: 0.35rem;
	}
	.banner .round {
		right: 0.75rem;
		width: 2.25rem;
		height: 2.25rem;
	}
	.banner .close {
		top: 0.75rem;
	}
	/* Down here it leaves the sky free for the fireworks. */
	.banner .pause {
		bottom: 0.75rem;
	}

	.months {
		position: relative;
		z-index: 2;
		display: grid;
		grid-template-columns: repeat(12, 1fr);
	}
	.months li {
		position: relative;
	}
	/* The line over the months fills up to where the visitor left off. */
	.months li::before,
	.months .here::after {
		content: '';
		position: absolute;
		left: 0;
		top: 0;
		z-index: 1;
		height: 2px;
		width: calc(var(--watched) * 100%);
		background: var(--honey);
		pointer-events: none;
	}
	.months .here::after {
		left: calc(var(--watched) * 100%);
		top: -3px;
		width: 8px;
		height: 8px;
		margin-left: -4px;
		border-radius: 999px;
	}
	.months a {
		display: block;
		padding: 0.75rem 0 0.8rem;
		text-align: center;
		font-size: 0.9rem;
		font-weight: 700;
		border-top: 2px solid rgb(255 210 126 / 0.35);
		transition:
			color 160ms ease,
			background 160ms ease,
			border-color 160ms ease;
	}
	.months a:hover {
		color: var(--honey);
		background: rgb(255 210 126 / 0.1);
		border-color: var(--honey);
	}
	.months a:focus-visible {
		outline-offset: -3px;
	}

	/* ---- The slim bar ---- */
	.slim {
		height: 108px;
		display: flex;
		align-items: center;
		gap: 1.5rem;
		padding: 0 1.75rem;
		background: #0b1822;
	}
	.slim .copy {
		position: relative;
		z-index: 1;
	}
	.slim .stage {
		top: 0;
		right: -62px;
		height: 100%;
		aspect-ratio: 8 / 1;
	}
	.slim .stage::after {
		content: '';
		position: absolute;
		inset: 0 auto 0 0;
		width: 18%;
		background: linear-gradient(90deg, #0b1822, rgb(11 24 34 / 0));
	}
	.slim .stage video {
		left: 56.1%;
		top: 16.5%;
		width: 7.7%;
		height: 55.5%;
	}
	.slim .title {
		font-size: 1.5rem;
	}
	.slim .line {
		font-size: 0.95rem;
		margin-top: 0.35rem;
	}
	.slim .short {
		display: none;
	}
	.slim .play {
		font-size: 0.95rem;
		padding: 0.65rem 1.15rem;
	}
	.slim .pause {
		right: 0.5rem;
		bottom: 0.5rem;
		width: 1.75rem;
		height: 1.75rem;
	}

	/* ---- Small laptops: the long line would push the button onto the TV ---- */
	@media (max-width: 1279px) {
		.slim .long {
			display: none;
		}
		.slim .short {
			display: block;
		}
	}

	/* ---- Tablets ---- */
	@media (min-width: 768px) and (max-width: 1099px) {
		.banner .art {
			height: auto;
			aspect-ratio: 1200 / 514;
		}
		.banner .stage {
			inset: 0;
			height: auto;
			aspect-ratio: auto;
		}
		.banner .stage video {
			left: 57.8%;
			top: 54.3%;
			width: 15.6%;
			height: 30.2%;
			transform: none;
		}
		.banner .copy {
			height: auto;
			aspect-ratio: calc(1200 * 0.47) / 514;
		}

		.slim {
			height: 132px;
			flex-direction: column;
			justify-content: center;
			align-items: flex-start;
			gap: 0.7rem;
			padding: 0 1.4rem;
		}
		.slim .stage {
			right: -76px;
		}
		.slim .title {
			font-size: 1.3rem;
		}
		.slim .line {
			font-size: 0.9rem;
			margin-top: 0.2rem;
		}
	}

	/* ---- Phones ---- */
	@media (max-width: 767px) {
		.banner .art {
			height: auto;
			aspect-ratio: 1000 / 608;
			max-height: 300px;
		}
		.banner .art,
		.slim {
			width: 100%;
		}
		/* Moved right so the window's edge falls outside, Skunky and the TV in. */
		.banner .stage {
			transform: translateX(6.1%);
		}
		.banner .art::after {
			background: linear-gradient(180deg, rgb(9 25 32 / 0) 72%, var(--night) 100%);
		}
		.banner .copy {
			position: static;
			width: auto;
			height: auto;
			padding: 1rem 1rem 1.1rem;
			gap: 0.6rem;
		}
		.banner .title {
			font-size: 1.65rem;
			max-width: 14rem;
		}
		.banner .play {
			width: 100%;
			justify-content: center;
			margin-top: 0.3rem;
		}
		.months {
			grid-template-columns: repeat(6, 1fr);
		}
		.months a {
			min-height: 44px;
		}

		.slim {
			height: 164px;
			flex-direction: column;
			justify-content: center;
			align-items: flex-start;
			gap: 0.7rem;
			padding: 0 0 0 1rem;
		}
		.slim .stage {
			right: 0;
			aspect-ratio: 1200 / 514;
		}
		.slim .stage::after {
			width: 62%;
			background: linear-gradient(
				90deg,
				#0b1822,
				rgb(11 24 34 / 0.75) 25%,
				rgb(11 24 34 / 0.6) 60%,
				rgb(11 24 34 / 0)
			);
		}
		.slim .stage video {
			left: 57.8%;
			top: 54.3%;
			width: 15.6%;
			height: 30.2%;
		}
		.slim .copy {
			max-width: 11.5rem;
		}
		.slim .title {
			font-size: 1.2rem;
		}
		.slim .line {
			font-size: 0.82rem;
			margin-top: 0.3rem;
		}
		.slim .play {
			font-size: 0.9rem;
			min-height: 44px;
			padding: 0 1rem;
		}
	}

	@media (prefers-reduced-motion: reduce) {
		.play,
		.round,
		.months a {
			transition: none;
		}
	}
</style>
