<script lang="ts">
	import { apiFetch } from '$lib/api';
	import { Button, Fold } from '$lib/components/ui';
	import type { PhoneLink, PrepareHandover } from '$lib/types/assist';
	import { errorText } from '$lib/utils/formModel';
	import { linkTime, waitsFor } from '$lib/utils/handover';

	/** The form waits for the owner: what for, and the link that shows its tab on a phone. */
	let { requestId, handover }: { requestId: number; handover: PrepareHandover } = $props();

	let link = $state<PhoneLink | null>(null);
	let error = $state('');
	let copied = $state(false);
	let asked = '';

	// A new wait has a new link; the old one is dead.
	$effect(() => {
		const wait = `${requestId} ${handover.kind} ${handover.expires_at}`;
		if (wait === asked) return;
		asked = wait;
		link = null;
		error = '';
		copied = false;
		apiFetch<PhoneLink>('/api/handover/link', {
			method: 'POST',
			body: JSON.stringify({ request_id: requestId })
		}).then(
			(found) => {
				if (asked === wait) link = found;
			},
			(e) => {
				if (asked === wait) error = errorText(e);
			}
		);
	});

	async function copy() {
		if (!link) return;
		try {
			await navigator.clipboard.writeText(link.url);
			copied = true;
		} catch {
			error = 'The link could not be copied. Select it and copy it yourself.';
		}
	}
</script>

<div class="space-y-2 rounded-[18px] bg-amber-500/15 px-4 py-3 text-sm" data-handover={requestId}>
	<p class="font-semibold text-amber-700 dark:text-amber-300">{waitsFor(handover.kind)}</p>
	<p class="max-w-[72ch]">
		Do it in its tab in the JobPilot Chrome, or open the tab on your phone with this link and press
		Done there. {linkTime(handover.expires_at)}
	</p>
	{#if link}
		<Button onclick={copy}>{copied ? 'Copied' : 'Copy the link'}</Button>
		<Fold>
			<a href={link.url} target="_blank" rel="noreferrer noopener" class="break-all text-primary underline">
				{link.url}
			</a>
		</Fold>
	{/if}
	{#if error}<p role="alert" class="break-words text-red-600 dark:text-red-400">{error}</p>{/if}
</div>
