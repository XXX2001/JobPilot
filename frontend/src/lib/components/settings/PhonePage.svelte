<script lang="ts">
	import { apiFetch } from '$lib/api';
	import type { PhoneSetting } from '$lib/types/assist';
	import { errorText } from '$lib/utils/formModel';
	import { addressProblem, reach } from '$lib/utils/handover';

	// The tabs of Settings stay mounted: load only once this one is shown.
	let { active }: { active: boolean } = $props();

	const id = $props.id();
	let setting = $state<PhoneSetting | null>(null);
	let on = $state(false);
	let address = $state('');
	let started = false;
	let busy = $state(false);
	let error = $state('');
	let saved = $state('');
	const problem = $derived(addressProblem(address));
	const changed = $derived(setting !== null && (on !== setting.on || address.trim() !== setting.address));

	function accept(value: PhoneSetting) {
		setting = value;
		on = value.on;
		address = value.address;
	}
	async function attempt(work: () => Promise<PhoneSetting>, done: string) {
		if (busy) return;
		busy = true;
		error = '';
		saved = '';
		try {
			accept(await work());
			saved = done;
		} catch (e) {
			error = errorText(e);
		} finally {
			busy = false;
		}
	}
	const load = () => attempt(() => apiFetch<PhoneSetting>('/api/handover'), '');
	const save = () =>
		attempt(
			() =>
				apiFetch<PhoneSetting>('/api/handover', {
					method: 'PUT',
					body: JSON.stringify({ on, address: address.trim() })
				}),
			'Saved.'
		);
	$effect(() => {
		if (active && !started) {
			started = true;
			void load();
		}
	});
</script>

<section class="mt-8 rounded-2xl border border-border/50 bg-card/40 p-4 sm:p-6 shadow-sm space-y-4">
	<h2 class="text-xl font-semibold">Your turn, from your phone</h2>
	<p class="text-sm text-muted-foreground">
		When a form waits for a CAPTCHA, a sign-in or a button that only you may press, JobPilot can make
		a link. The link opens a page that shows that one tab and passes your taps and your text on to it.
		You do the step yourself and press Done; JobPilot then goes on. JobPilot and its models do nothing
		in the tab meanwhile.
	</p>
	<p class="text-sm text-muted-foreground">
		The page controls a browser that is signed in to your accounts. A link works for 15 minutes, for
		one tab, and ends when you press Done. Anyone who has the link and can reach the address below can
		use it until then.
	</p>
	{#if setting}
		<form onsubmit={(e) => { e.preventDefault(); save(); }} class="space-y-4">
			<label class="flex items-start gap-3 rounded-xl border border-border/60 bg-background/50 p-3 text-sm">
				<input type="checkbox" bind:checked={on} disabled={busy} class="mt-1 accent-primary" />
				<span>Make a link when a form waits for me</span>
			</label>
			<div class="space-y-1.5 text-sm">
				<label for="{id}-address" class="font-medium">Address that your phone reaches</label>
				<input
					id="{id}-address"
					type="url"
					inputmode="url"
					bind:value={address}
					disabled={busy}
					placeholder="https://laptop.example.ts.net"
					aria-describedby="{id}-address-note"
					aria-invalid={problem ? 'true' : undefined}
					class="w-full rounded-lg border border-border/60 bg-background/50 px-3 py-2"
				/>
				<p id="{id}-address-note" class="text-xs text-muted-foreground">
					The HTTPS address that <code>tailscale serve</code> gives for JobPilot's port. Leave it empty
					and the link opens on this computer only. JobPilot does not change your network: see
					"From your phone" in the browser guide.
				</p>
				{#if problem}<p role="alert" class="text-xs text-red-600 dark:text-red-400">{problem}</p>{/if}
			</div>
			<p class="text-sm" role="status">{reach(setting)}</p>
			<p class="text-xs text-muted-foreground">
				{setting.alerts
					? 'NTFY_URL is set: the link is also sent there. Whoever can read that topic gets the link.'
					: 'Without NTFY_URL the link is shown only in the list of forms.'}
			</p>
			<button
				type="submit"
				disabled={busy || !changed || Boolean(problem)}
				class="text-sm font-medium px-5 py-2.5 rounded-lg bg-primary text-primary-foreground hover:bg-primary/90 shadow-sm disabled:opacity-50"
			>
				Save
			</button>
		</form>
	{:else if !error}
		<p class="text-sm text-muted-foreground">Loading…</p>
	{/if}
	{#if error}
		<div role="alert" class="rounded-lg border border-destructive/30 bg-destructive/10 p-3 text-sm">
			<p>{error}</p>
			{#if !setting}<button type="button" onclick={load} class="mt-2 rounded-lg border border-border px-3 py-1.5 hover:bg-accent">Retry</button>{/if}
		</div>
	{/if}
	{#if saved}<p role="status" class="text-sm">{saved}</p>{/if}
</section>
