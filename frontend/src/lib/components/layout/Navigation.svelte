<script lang="ts">
	import { page } from '$app/stores';
	import { browser } from '$app/environment';
	import { availableDates } from '$lib/stores/dateStore';
	import { FILM_URL, promotionIsOn } from '$lib/services/yearInReview';
	import { CATEGORY_CONFIG, type Category } from '$lib/types';

	const categories: Category[] = ['news', 'research', 'social', 'reddit'];

	// Guard searchParams access for prerendering compatibility
	$: pathname = $page.url.pathname;
	$: dateParam = browser ? $page.url.searchParams.get('date') : null;
	$: categoryParam = browser ? $page.url.searchParams.get('category') : null;
	$: hasExplicitDate = !!dateParam;

	// Explicit active state computations
	$: homeActive = pathname === '/' && !categoryParam;
	$: archiveActive = pathname === '/archive';
	$: aboutActive = pathname === '/about';

	function getCategoryHref(category: Category): string {
		return hasExplicitDate && dateParam
			? `/?date=${dateParam}&category=${category}`
			: `/?category=${category}`;
	}
</script>

<nav aria-label="Main" class="bg-white dark:bg-trend-gray-800 border-b border-gray-200 dark:border-trend-gray-700 sticky top-0 z-50">
	<div class="max-w-7xl mx-auto px-4 sm:px-6 lg:px-8">
		<div class="flex items-center h-14">
			<!-- Main navigation -->
			<ul class="flex w-full items-center justify-evenly sm:justify-start sm:w-auto sm:gap-1">
				<!-- Home: icon on mobile (no bg), text+bg on desktop.
				     On mobile the link is a flex box: an inline link around the block
				     icon splits into fragments 20px wide, too small a target. The
				     negative margin takes back the link's side padding, so the icon
				     stays where it was. Archive below is the same. -->
				<li>
					<a
						href="/"
						class="nav-link tap max-sm:flex max-sm:-mx-1.5 whitespace-nowrap hover:bg-transparent sm:hover:bg-trend-gray-200 {homeActive ? 'text-trend-red-text sm:bg-trend-red/10' : ''}"
						aria-label="Home"
						aria-current={homeActive ? 'page' : undefined}
					>
						<svg
							aria-hidden="true"
							class="w-5 h-5 sm:hidden"
							fill="none"
							viewBox="0 0 24 24"
							stroke="currentColor"
							stroke-width="2"
						>
							<path stroke-linecap="round" stroke-linejoin="round" d="M3 12l2-2m0 0l7-7 7 7M5 10v10a1 1 0 001 1h3m10-11l2 2m-2-2v10a1 1 0 01-1 1h-3m-6 0a1 1 0 001-1v-4a1 1 0 011-1h2a1 1 0 011 1v4a1 1 0 001 1m-6 0h6" />
						</svg>
						<span class="hidden sm:inline">Home</span>
					</a>
				</li>

				<!-- Categories: text on all sizes, standard active styling -->
				{#each categories as category}
					<li>
						<a
							href={getCategoryHref(category)}
							class="nav-link tap whitespace-nowrap {categoryParam === category ? 'nav-link-active' : ''}"
							aria-current={categoryParam === category ? 'page' : undefined}
						>
							<span
								aria-hidden="true"
								class="w-2 h-2 rounded-full inline-block mr-1"
								style="background-color: {CATEGORY_CONFIG[category].color}"
							></span>
							<!--
								Long labels are held back to `lg:`, not `sm:`.

								Measured at 640px: the seven items need 786px of content against
								592px of track, so the full-label set ("AI News" / "Social Media" /
								"Reddit Discussions" …) overflowed the viewport by 194px from the
								moment `sm:` fired. They do not actually fit until ~836px. Short
								labels plus the tightened `lg:px-4` padding fit comfortably in the
								tablet band, and 1024px up is byte-identical to before.
							-->
							<span class="lg:hidden">{CATEGORY_CONFIG[category].shortTitle}</span>
							<span class="hidden lg:inline">{CATEGORY_CONFIG[category].title}</span>
						</a>
					</li>
				{/each}

				<!-- Archive: icon on mobile (no bg), text+bg on desktop -->
				<li>
					<a
						href="/archive"
						class="nav-link tap max-sm:flex max-sm:-mx-1.5 whitespace-nowrap hover:bg-transparent sm:hover:bg-trend-gray-200 {archiveActive ? 'text-trend-red-text sm:bg-trend-red/10' : ''}"
						aria-label="Archive"
						aria-current={archiveActive ? 'page' : undefined}
					>
						<svg
							aria-hidden="true"
							class="w-5 h-5 sm:hidden"
							fill="none"
							viewBox="0 0 24 24"
							stroke="currentColor"
							stroke-width="2"
						>
							<path stroke-linecap="round" stroke-linejoin="round" d="M8 7V3m8 4V3m-9 8h10M5 21h14a2 2 0 002-2V7a2 2 0 00-2-2H5a2 2 0 00-2 2v12a2 2 0 002 2z" />
						</svg>
						<span class="hidden sm:inline">Archive</span>
					</a>
				</li>

				<!-- About: desktop only (mobile users access via footer) -->
				<li class="hidden sm:block">
					<a
						href="/about"
						class="nav-link tap whitespace-nowrap {aboutActive ? 'text-trend-red-text bg-trend-red/10' : ''}"
						aria-current={aboutActive ? 'page' : undefined}
					>
						About
					</a>
				</li>

				<!-- The Year in Review film, while it is promoted (yearInReview.ts).
				     Shown only where the row has room for an eighth item. -->
				{#if promotionIsOn($availableDates[0], new Date())}
					<li class="review-item">
						<a href={FILM_URL} target="_blank" rel="noopener" class="nav-link tap whitespace-nowrap review-link">
							<svg class="review-icon" width="13" height="13" viewBox="0 0 24 24" aria-hidden="true">
								<path d="M6 3.9Q6 1.8 8 3L21 10.7Q23 12 21 13.3L8 21Q6 22.2 6 20.1Z" fill="currentColor" />
							</svg>
							2026 in Review
						</a>
					</li>
				{/if}
			</ul>
		</div>
	</div>
</nav>

<style>
	.review-item {
		display: none;
	}
	.review-link {
		display: inline-flex;
		align-items: center;
		gap: 0.45rem;
		font-weight: 600;
		color: #8a5a00;
	}
	:global(.dark) .review-link {
		color: #ffd27e;
	}
	/* 768-1023px uses the short category labels, 1024px up the long ones. */
	@media (min-width: 800px) {
		.review-item {
			display: block;
		}
	}
	@media (min-width: 1024px) and (max-width: 1099px) {
		.review-icon {
			display: none;
		}
		.review-link {
			padding-left: 0.25rem;
			padding-right: 0.25rem;
		}
	}
</style>
