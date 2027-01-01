<script lang="ts">
	import { apiFetch } from '$lib/api';
	import { Button, Card, Chip, Loading, Row, Rows } from '$lib/components/ui';
	import Switch from './Switch.svelte';

	interface SiteItem {
		name: string;
		display_name: string;
		type: string;
		requires_login: boolean;
		base_url: string;
		enabled: boolean;
		has_session: boolean;
	}

	interface JobSiteAccount {
		key: string;
		method: string;
		email: string;
		status: string;
		created_at: string;
		last_used_at: string | null;
		login_url: string;
		note: string;
	}

	// `refreshKey` is bumped by the shell after a credential session is cleared,
	// so the session badges here stay in sync even while this tab is mounted-but-hidden.
	let { error = $bindable(''), refreshKey = 0 }: { error: string; refreshKey?: number } = $props();

	let sitesList = $state<SiteItem[]>([]);
	let sitesLoading = $state(true);
	let siteTogglingMap = $state<Record<string, boolean>>({});
	let accounts = $state<JobSiteAccount[]>([]);
	let accountsLoading = $state(true);
	let accountDeleting = $state<Record<string, boolean>>({});

	async function loadAccounts() {
		accountsLoading = true;
		try {
			accounts = await apiFetch<JobSiteAccount[]>('/api/settings/job-site-accounts');
		} catch (e) {
			error = e instanceof Error ? e.message : 'Could not load job-site accounts';
		} finally {
			accountsLoading = false;
		}
	}

	async function deleteAccount(key: string) {
		if (!confirm(`Remove ${key} from the list? The account on the site itself is not deleted.`)) return;
		accountDeleting = { ...accountDeleting, [key]: true };
		try {
			await apiFetch<void>(`/api/settings/job-site-accounts/${encodeURIComponent(key)}`, { method: 'DELETE' });
			accounts = accounts.filter((account) => account.key !== key);
		} catch (e) {
			error = e instanceof Error ? e.message : 'Could not delete job-site account';
		} finally {
			accountDeleting = { ...accountDeleting, [key]: false };
		}
	}

	function loginHref(value: string): string | null {
		try {
			const url = new URL(value);
			return ['https:', 'http:'].includes(url.protocol) ? url.href : null;
		} catch {
			return null;
		}
	}

	function accountDate(value: string | null): string {
		if (!value) return '—';
		// Registry timestamps are stored in UTC without a timezone suffix.
		const utc = /(?:Z|[+-]\d{2}:\d{2})$/i.test(value) ? value : `${value}Z`;
		return new Date(utc).toLocaleString();
	}

	async function loadSites() {
		sitesLoading = true;
		try {
			sitesList = await apiFetch<SiteItem[]>('/api/settings/sites');
		} catch {
			//
		} finally {
			sitesLoading = false;
		}
	}

	async function toggleSite(site: SiteItem) {
		siteTogglingMap = { ...siteTogglingMap, [site.name]: true };
		try {
			await apiFetch(`/api/settings/sites/${site.name}`, {
				method: 'PUT',
				body: JSON.stringify({ enabled: !site.enabled })
			});
			sitesList = sitesList.map((s) => s.name === site.name ? { ...s, enabled: !s.enabled } : s);
		} catch (e: any) {
			error = e.message ?? 'Toggle failed';
		} finally {
			siteTogglingMap = { ...siteTogglingMap, [site.name]: false };
		}
	}

	function host(value: string): string {
		try {
			return new URL(value).hostname.replace(/^www\./, '');
		} catch {
			return value;
		}
	}

	// Runs once on mount and again whenever `refreshKey` changes.
	$effect(() => {
		void refreshKey;
		loadSites();
		loadAccounts();
	});
</script>

<Card title="Job Sources" sub="A site that is off is not searched.">
	{#if sitesLoading}
		<Loading rows={4} />
	{:else}
		<ul class="-mx-2.5 grid grid-cols-1 gap-x-5 gap-y-0.5 md:grid-cols-2">
			{#each sitesList as site (site.name)}
				<Row title={site.display_name} sub={site.base_url ? host(site.base_url) : site.type}>
					{#snippet side()}{#if site.has_session}<Chip tone="good">Session</Chip>{/if}{/snippet}
					{#snippet actions()}
						<Switch on={site.enabled} aria-label="Toggle {site.display_name}" onclick={() => toggleSite(site)} disabled={siteTogglingMap[site.name]} />
					{/snippet}
				</Row>
			{/each}
		</ul>
	{/if}
</Card>

<Card title="Job-site accounts">
	{#if accountsLoading}
		<Loading label="Loading accounts" rows={2} />
	{:else if accounts.length === 0}
		<p class="text-sm text-muted-foreground">JobPilot lists accounts here when it signs up or signs in on a job site.</p>
	{:else}
		<Rows>
			{#each accounts as account (account.key)}
				{@const href = loginHref(account.login_url)}
				<Row title={account.key} sub={account.email}>
					{#snippet side()}<Chip>{account.status}</Chip>{/snippet}
					<dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm">
						<dt class="text-muted-foreground">Method</dt><dd class="capitalize">{account.method}</dd>
						<dt class="text-muted-foreground">Created</dt><dd>{accountDate(account.created_at)}</dd>
						<dt class="text-muted-foreground">Last used</dt><dd>{accountDate(account.last_used_at)}</dd>
					</dl>
					<div class="mt-3 flex flex-wrap gap-2">
						{#if href}<Button href={href} target="_blank" rel="noopener noreferrer">Sign in</Button>{/if}
						<Button kind="danger" aria-label="Delete account for {account.key}" disabled={accountDeleting[account.key]} onclick={() => deleteAccount(account.key)}>
							{accountDeleting[account.key] ? 'Deleting…' : 'Delete'}
						</Button>
					</div>
				</Row>
			{/each}
		</Rows>
	{/if}
</Card>
