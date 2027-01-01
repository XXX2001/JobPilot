<script lang="ts">
	import GmailConnectCard from '$lib/components/GmailConnectCard.svelte';
	import MailboxTrackingCard from '$lib/components/MailboxTrackingCard.svelte';
</script>

<div class="space-y-6">
	<div class="mb-4">
		<h2 class="text-xl font-semibold mb-1">Integrations</h2>
		<p class="text-sm text-muted-foreground">Connect external accounts to enrich JobPilot with your existing data.</p>
	</div>
	<GmailConnectCard />
	<MailboxTrackingCard />
</div>
