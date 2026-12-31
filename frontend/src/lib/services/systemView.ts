/** The words of the System screen, apart from its markup. */
import type { Accounts, Balance, Connection, HostJob, SystemScreen, Tone } from '$lib/types/admin';
import { whenText } from './activityView.ts';
import { longDate } from './heroView.ts';

export interface Line {
	text: string;
	/** "none" without an icon: a fact, or something that is not known. */
	tone: Tone;
}
const line = (tone: Tone, text: string): Line => ({ tone, text });
const short = (commit: string) => commit.slice(0, 8);

// --- the site ------------------------------------------------------------------

export function liveLine(site: SystemScreen['site']): Line {
	if (!site.commit) return line('none', 'Unknown. The version on the host could not be read.');
	const live = short(site.commit);
	if (site.refused) {
		return line(
			'bad',
			`${live}. The newer ${short(site.refused)} was refused, because its signature was not accepted.`
		);
	}
	if (!site.main) {
		return line('none', `${live}. Whether it is the newest is unknown, because GitHub could not be read.`);
	}
	if (site.main === site.commit) return line('ok', `${live}, the newest on main`);
	return line('low', `${live}. Main has a newer one, ${short(site.main)}.`);
}

export function deployLine(site: SystemScreen['site'], now = new Date()): Line {
	const { deploy } = site;
	if (!site.log_read) return line('none', 'Unknown. The deploy log could not be read.');
	if (!deploy) return line('none', 'Unknown. The end of the deploy log has none.');
	const signature = {
		accepted: 'signature accepted',
		refused: 'signature refused',
		bypassed: 'signature not checked'
	};
	const said = `${whenText(deploy.at, now)}, ${deploy.signature ? signature[deploy.signature] : 'signature unknown'}`;
	if (deploy.signature === 'refused') return line('bad', `${said}. Nothing was deployed.`);
	if (!deploy.ended) return line('low', `${said}. The log does not say that it finished.`);
	const text = `${said}, ${deploy.mirror === 'pushed' ? 'mirror pushed' : 'mirror unknown'}`;
	return line(deploy.signature === 'accepted' ? 'none' : 'low', text);
}

export function pagesLine(pages: SystemScreen['site']['pages']): Line {
	if (!pages.answered) return line('none', 'Unknown. The site did not answer.');
	if (!pages.built) {
		return line('none', 'Unknown. These pages do not say what they were built from. The next rebuild adds it.');
	}
	const from = `Built from ${short(pages.built)}.`;
	if (pages.waiting === null) return line('none', `${from} Whether newer page changes wait is unknown.`);
	if (!pages.waiting) return line('ok', `${from} No newer page changes.`);
	return line(
		'low',
		`${from} ${pages.waiting === 1 ? '1 newer page change waits' : `${pages.waiting} newer page changes wait`} for a rebuild.`
	);
}

// --- the panel -------------------------------------------------------------------

export function serviceLine(service: SystemScreen['panel']['service']): Line {
	if (service.current === null) return line('none', 'Unknown. It could not be compared with the host.');
	const from = service.commit && `Built from ${short(service.commit)}.`;
	return service.current
		? line('ok', `${from ?? 'Same as the host.'} No newer changes.`)
		: line('low', `${from ?? 'Older than the site.'} An update is ready.`);
}

export function panelPagesLine(pages: SystemScreen['panel']['pages']): Line {
	if (pages.same === null) return line('none', 'Unknown. They could not be compared with the site.');
	const from = pages.built && `built from ${short(pages.built)}`;
	if (pages.same) return line('ok', from ? `Same as the site, ${from}` : 'Same as the site');
	return line(
		'low',
		`${from ? `B${from.slice(1)}, not` : 'Not'} the same as the site. A rebuild copies them again.`
	);
}

// --- the jobs -------------------------------------------------------------------

const TITLES: Record<HostJob['action'], Record<HostJob['state'], string>> = {
	'rebuild-web': {
		running: 'Rebuilding the site',
		succeeded: 'Site is serving',
		failed: 'Rebuild failed',
		unknown: 'How the rebuild ended is unknown'
	},
	'git-sync': {
		running: 'Syncing the site with main',
		succeeded: 'Synced with main',
		failed: 'Sync failed',
		unknown: 'How the sync ended is unknown'
	},
	'admin-redeploy': {
		running: 'Updating the panel',
		succeeded: 'Panel updated',
		failed: 'Update failed',
		unknown: 'How the update ended is unknown'
	}
};
const NOTES: Partial<Record<HostJob['action'], string>> = {
	'rebuild-web': 'The earlier site stays up until the new one is built.',
	'admin-redeploy': 'The panel restarts at the end. This page reconnects by itself.'
};

export function jobLine(job: HostJob): {
	icon: 'spinner' | 'ok' | 'failed' | 'warning';
	tone: Tone;
	title: string;
	text: string;
} {
	const [icon, tone] = {
		running: ['spinner', 'none'],
		succeeded: ['ok', 'ok'],
		failed: ['failed', 'bad'],
		unknown: ['warning', 'low']
	}[job.state] as ['spinner', Tone];
	const text = job.state === 'running' ? (NOTES[job.action] ?? '') : job.reason;
	return { icon, tone, title: TITLES[job.action][job.state], text };
}

// --- the accounts ------------------------------------------------------------------

export const KEY_HELP =
	'https://github.com/flyryan/ai-news-aggregator/blob/main/deploy/README.md#set-a-key';

const USES: [string, string][] = [
	['scrapecreators', 'Reddit'],
	['socialdata', 'Twitter'],
	['openrouter', 'Writing and heroes']
];
const CONNECTIONS: Record<Connection, Line> = {
	working: line('ok', 'Working'),
	failing: line('bad', 'Not working'),
	not_set: line('none', 'Not set'),
	unknown: line('none', 'Unknown')
};

export interface AccountRow {
	name: string;
	use: string;
	/** Null when the account has none, which is not the same as "Unknown". */
	balance: string | null;
	tone: Tone;
	recent: string | null;
	next: string;
	/** The last reading, when there is no current one. */
	last: { text: string; read_at: string } | null;
	connection: Line;
	link: { label: string; href: string } | null;
}

function vendorRow(account: Balance, use: string): AccountRow {
	const unset = account.connection === 'not_set';
	return {
		name: account.label,
		use,
		balance: account.text ?? 'Unknown',
		tone: account.state === 'empty' ? 'bad' : account.state === 'low' ? 'low' : 'none',
		recent: account.daily_text ? `About ${account.daily_text.replace(' credits', '')} a day` : 'Unknown',
		next: unset ? 'Add the key to see the balance' : account.note,
		last: account.last,
		connection: CONNECTIONS[account.connection],
		link: unset
			? { label: 'How to add it', href: KEY_HELP }
			: { label: 'Open billing', href: account.billing_url }
	};
}

export function githubRow(github: Accounts['github'], now = new Date()): AccountRow {
	const ends = {
		none: 'GitHub reports no expiry date',
		unreadable: 'The expiry date that GitHub reports could not be read'
	};
	let next = github.reason ?? '';
	if (github.state === 'not_set') next = 'Add a token to start re-runs and read logs';
	else if (github.state === 'working' && github.expires) {
		next =
			ends[github.expires as 'none'] ??
			`Token expires ${longDate(new Date(github.expires).toLocaleDateString('en-CA', { timeZone: 'America/New_York' }), now)}`;
	}
	return {
		name: 'GitHub',
		use: 'Runs and publishing',
		balance: null,
		tone: 'none',
		recent: null,
		next,
		last: null,
		connection: CONNECTIONS[github.state],
		link: github.state === 'not_set' ? { label: 'How to add it', href: KEY_HELP } : null
	};
}

export function accountRows(accounts: Accounts, now = new Date()): AccountRow[] {
	const rows = USES.flatMap(([vendor, use]) => {
		const account = accounts.balances.find((balance) => balance.vendor === vendor);
		return account ? [vendorRow(account, use)] : [];
	});
	return [...rows, githubRow(accounts.github, now)];
}
