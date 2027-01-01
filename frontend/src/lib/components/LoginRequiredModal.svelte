<script lang="ts">
	import { loginPrompt, send } from '$lib/stores/websocket';
	import { Button } from '$lib/components/ui';
	import { focusTrap } from '$lib/utils/focusTrap';

	function handleDone() {
		send({ type: 'login_done', site: $loginPrompt!.site });
		loginPrompt.set(null);
	}

	function handleCancel() {
		send({ type: 'login_cancel', site: $loginPrompt!.site });
		loginPrompt.set(null);
	}

	function capitalize(str: string) {
		if (!str) return '';
		return str.charAt(0).toUpperCase() + str.slice(1);
	}

	function onBackdropClick(e: MouseEvent) {
		if (e.target === e.currentTarget) handleCancel();
	}

	function onKeydown(e: KeyboardEvent) {
		if ($loginPrompt && e.key === 'Escape') {
			e.preventDefault();
			handleCancel();
		}
	}
</script>

<svelte:window onkeydown={onKeydown} />

{#if $loginPrompt}
	<!-- svelte-ignore a11y_click_events_have_key_events -->
	<!-- svelte-ignore a11y_no_static_element_interactions -->
	<div
		class="fixed inset-0 z-[100] flex items-end justify-center bg-black/60 md:items-center md:p-6"
		onclick={onBackdropClick}
	>
		<div
			class="flex max-h-[88dvh] w-full flex-col gap-3.5 overflow-y-auto rounded-t-card bg-card px-6 py-6 shadow-2xl md:max-w-lg md:rounded-card"
			role="dialog"
			tabindex="-1"
			aria-modal="true"
			aria-labelledby="login-required-title"
			aria-describedby="login-required-desc"
			use:focusTrap
		>
			<div>
				<h2 id="login-required-title" class="text-xl font-semibold">Login Required</h2>
				<p class="text-sm text-muted-foreground">
					{capitalize($loginPrompt.site)} asks you to sign in.
				</p>
			</div>
			<p id="login-required-desc" class="text-base [overflow-wrap:anywhere]">{$loginPrompt.text}</p>
			<div class="flex flex-wrap justify-end gap-2.5">
				<Button onclick={handleCancel}>Cancel</Button>
				<Button kind="primary" onclick={handleDone}>Done</Button>
			</div>
		</div>
	</div>
{/if}
