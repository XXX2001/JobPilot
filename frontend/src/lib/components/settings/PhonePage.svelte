<script lang="ts">
	import { apiFetch } from '$lib/api';
	import { Button, Card, Field, Fold, Loading, Notice } from '$lib/components/ui';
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

<Card title="Your turn, from your phone">
	<p class="max-w-[72ch] text-sm text-muted-foreground">For a CAPTCHA, a sign-in or a button that only you may press, JobPilot can make a link to that one tab.</p>
	<Fold label="How the link works">
		<div class="max-w-[72ch] space-y-2 text-muted-foreground">
			<p>When a form waits for a CAPTCHA, a sign-in or a button that only you may press, JobPilot can make a link. The link opens a page that shows that one tab and passes your taps and your text on to it. You do the step yourself and press Done; JobPilot then goes on. JobPilot and its models do nothing in the tab meanwhile.</p>
			<p>The page controls a browser that is signed in to your accounts. A link works for 15 minutes, for one tab, and ends when you press Done. Anyone who has the link and can reach the address below can use it until then.</p>
		</div>
	</Fold>
	{#if setting}
		<form onsubmit={(e) => { e.preventDefault(); save(); }} class="flex flex-col gap-4">
			<label class="flex min-h-11 items-center gap-3 text-sm">
				<input type="checkbox" bind:checked={on} disabled={busy} class="check" />
				<span>Make a link when a form waits for me</span>
			</label>
			<div class="flex flex-col gap-1.5">
				<label for="{id}-address" class="text-sm font-medium">Address that your phone reaches</label>
				<input
					id="{id}-address"
					type="url"
					inputmode="url"
					bind:value={address}
					disabled={busy}
					placeholder="https://laptop.example.ts.net"
					aria-describedby="{id}-address-note"
					aria-invalid={problem ? 'true' : undefined}
					class="field"
				/>
				<p id="{id}-address-note" class="max-w-[72ch] text-xs text-muted-foreground">
					The HTTPS address that <code>tailscale serve</code> gives for JobPilot's port. Leave it empty
					and the link opens on this computer only. JobPilot does not change your network: see
					"From your phone" in the browser guide.
				</p>
				{#if problem}<p role="alert" class="text-xs text-red-400">{problem}</p>{/if}
			</div>
			<p class="text-sm" role="status">{reach(setting)}</p>
			<p class="text-xs text-muted-foreground">
				{setting.alerts
					? 'NTFY_URL is set: the link is also sent there. Whoever can read that topic gets the link.'
					: 'Without NTFY_URL the link is shown only in the list of forms.'}
			</p>
			<div><Button type="submit" disabled={busy || !changed || Boolean(problem)}>Save</Button></div>
		</form>
	{:else if !error}
		<Loading rows={2} />
	{/if}
	{#if error}
		<Notice kind="bad">{error}</Notice>
		{#if !setting}<div><Button onclick={load}>Retry</Button></div>{/if}
	{/if}
	{#if saved}<Notice kind="good">{saved}</Notice>{/if}
</Card>
