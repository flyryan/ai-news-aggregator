import adapter from '@sveltejs/adapter-static';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';

/** @type {import('@sveltejs/kit').Config} */
const config = {
	preprocess: vitePreprocess(),

	kit: {
		adapter: adapter({
			pages: '../web',
			assets: '../web',
			fallback: 'index.html',
			precompress: false,
			strict: true
		}),
		// Served as /_app/version.json. Without a commit it is the time of the build.
		version: { name: process.env.SITE_COMMIT || Date.now().toString() },
		paths: {
			base: ''
		},
		prerender: {
			handleHttpError: ({ path, referrer, message }) => {
				// Ignore 404s for /data/ paths - these are runtime files, not built
				if (path.startsWith('/data/')) {
					return;
				}
				// Throw for all other errors
				throw new Error(message);
			}
		},
		// script-src gets per-page 'sha256-…' hashes for SvelteKit's inline hydration
		// script at build time; frame-ancestors is auto-omitted from the <meta> tag by
		// SvelteKit and enforced by the nginx header instead.
		csp: {
			mode: 'hash',
			directives: {
				'default-src': ['self'],
				// Cloudflare Web Analytics. Cloudflare injects the beacon as
				// beacon.min.js/v<hash>; a CSP source path without a trailing slash
				// matches that exact path only, so the versioned URL needs the
				// trailing-slash form (a path prefix). The bare form stays for the
				// unversioned URL.
				'script-src': [
					'self',
					'https://static.cloudflareinsights.com/beacon.min.js',
					'https://static.cloudflareinsights.com/beacon.min.js/'
				],
				'style-src': ['self', 'unsafe-inline'],
				'img-src': ['self', 'data:'],
				'font-src': ['self'],
				'connect-src': ['self'],
				'worker-src': ['self'],
				'object-src': ['none'],
				'base-uri': ['self'],
				'frame-ancestors': ['self']
			}
		}
	}
};

export default config;
