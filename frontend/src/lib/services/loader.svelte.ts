/** One block of a screen: what it shows, and whether that is current. */
import { checkedAt } from '$lib/stores/adminStatus';

const REFRESH_MS = 60_000;

export class Loader<T> {
	/** Stays on the screen when a later read fails. */
	data = $state.raw<T | null>(null);
	error = $state<string | null>(null);
	/** When `data` was read. */
	readAt = $state<Date | null>(null);
	#read: () => Promise<T>;
	#reads = 0;

	constructor(read: () => Promise<T>) {
		this.#read = read;
	}

	load = async (): Promise<void> => {
		const read = ++this.#reads;
		try {
			const data = await this.#read();
			if (read !== this.#reads) return; // something newer was asked for meanwhile
			this.data = data;
			this.readAt = new Date();
			this.error = null;
			checkedAt.set(this.readAt);
		} catch (e) {
			if (read !== this.#reads) return;
			this.error = e instanceof Error ? e.message : 'It could not be loaded.';
		}
	};

	/** Forget what was shown, because something else is wanted now. */
	restart = (): Promise<void> => {
		this.data = null;
		this.error = null;
		return this.load();
	};
}

/** Read again every minute, and as soon as the page is looked at again. */
export function keepFresh(...loaders: Loader<unknown>[]): () => void {
	const refresh = () => {
		if (document.visibilityState === 'visible') loaders.forEach((loader) => loader.load());
	};
	const timer = setInterval(refresh, REFRESH_MS);
	document.addEventListener('visibilitychange', refresh);
	return () => {
		clearInterval(timer);
		document.removeEventListener('visibilitychange', refresh);
	};
}
