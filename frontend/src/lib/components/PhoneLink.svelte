<script lang="ts">
	import { apiFetch } from '$lib/api';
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

<div class="mt-2 space-y-1.5 rounded-md border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs" data-handover={requestId}>
	<p class="font-medium text-amber-700 dark:text-amber-300">{waitsFor(handover.kind)}</p>
	<p class="text-muted-foreground">
		Do it in its tab in the JobPilot Chrome, or open the tab on your phone with this link and press
		Done there. {linkTime(handover.expires_at)}
	</p>
	{#if link}
		<p class="flex flex-wrap items-center gap-2">
			<a
				href={link.url}
				target="_blank"
				rel="noreferrer noopener"
				class="text-primary min-w-0 break-all underline"
			>
				{link.url}
			</a>
			<button
				type="button"
				onclick={copy}
				class="border-border hover:bg-accent shrink-0 rounded-md border px-2 py-1"
			>
				{copied ? 'Copied' : 'Copy the link'}
			</button>
		</p>
	{/if}
	{#if error}<p role="alert" class="break-words text-red-600 dark:text-red-400">{error}</p>{/if}
</div>
