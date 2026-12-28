<script lang="ts" module>
	export interface ApplyReview {
		jobId: number;
		method: string;
		fields?: Record<string, string>;
		screenshot?: string;
		reviewId?: string;
		revision?: number;
		note?: string;
	}
</script>

<script lang="ts">
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { messages, onWsConnect, send } from '$lib/stores/websocket';
	import { focusTrap } from '$lib/utils/focusTrap';
	import { errorText } from '$lib/utils/formModel';
	import {
		addPendingReviewId,
		loadPendingReviewIds,
		removePendingReviewId,
		reviewStateToModal,
		savePendingReviewIds
	} from '$lib/utils/pendingReview';
	import { reviewAfterConflict, submitReviewDecision } from '$lib/utils/reviewDecision';

	/** The confirmation before an automatic submission (W07), on either phase of the queue page. */
	let { review = $bindable(null) }: { review?: ApplyReview | null } = $props();

	/** W07: the decision is in flight; the modal stays until it is acknowledged. */
	let deciding = $state(false);
	let decisionError = $state('');

	$effect(() => {
		const lastMsg = $messages[$messages.length - 1];
		if (lastMsg?.type !== 'apply_review') return;
		review = {
			jobId: lastMsg.job_id,
			method: 'auto',
			fields: lastMsg.filled_fields,
			screenshot: lastMsg.screenshot_base64 ?? undefined,
			reviewId: lastMsg.review_id ?? undefined,
			revision: lastMsg.revision ?? undefined,
			note: lastMsg.note ?? undefined
		};
		decisionError = '';
		// Mirror the awaiting job id so the review survives a WS reconnect/reload.
		savePendingReviewIds(addPendingReviewId(loadPendingReviewIds(), lastMsg.job_id));
	});

	/** W07: approve/cancel the exact snapshot shown; close only on acknowledgment. */
	export async function decide(decision: 'approve' | 'cancel') {
		const modal = review;
		if (!modal || deciding) return;
		if (!modal.reviewId || !modal.revision) {
			if (decision === 'cancel') {
				// No review identity to name: abort the attempt itself (I8).
				send({ type: 'cancel_apply', job_id: modal.jobId });
				review = null;
				savePendingReviewIds(removePendingReviewId(loadPendingReviewIds(), modal.jobId));
				return;
			}
			decisionError = 'This review has no identity yet — reload it before deciding.';
			return;
		}
		deciding = true;
		decisionError = '';
		try {
			await submitReviewDecision(
				{ jobId: modal.jobId, reviewId: modal.reviewId, revision: modal.revision },
				decision,
				decision === 'approve' ? { ...(modal.fields ?? {}) } : {}
			);
			review = null;
			savePendingReviewIds(removePendingReviewId(loadPendingReviewIds(), modal.jobId));
		} catch (e: any) {
			decisionError = errorText(e);
			if (e?.status === 409) {
				// Stale or already decided: show the review waiting now, or close
				// when none is (its buttons could only fail) (I8).
				const fresh = await reviewAfterConflict(modal.jobId);
				if (fresh) {
					review = fresh;
				} else {
					review = null;
					savePendingReviewIds(removePendingReviewId(loadPendingReviewIds(), modal.jobId));
				}
			}
		} finally {
			deciding = false;
		}
	}

	/**
	 * Recover an in-flight apply-review after a WS reconnect or page reload.
	 *
	 * The single-modal UI shows at most one review at a time, so bail early if a
	 * modal is already open. For each persisted job id we re-fetch the engine
	 * snapshot; a 404/error means the review is gone, so we drop that id.
	 */
	async function recoverPendingReviews() {
		if (review) return;
		for (const id of loadPendingReviewIds()) {
			try {
				const payload = await apiFetch(`/api/applications/${id}/review-state`);
				const modal = reviewStateToModal(payload);
				// Re-check after the await: a live `apply_review` for another job may
				// have opened a modal while we were fetching — don't clobber it.
				if (modal && !review) {
					review = modal;
					return;
				}
			} catch (e: any) {
				// apiFetch throws `API error <status>: ...` for non-2xx and on network
				// errors. Only a confirmed 404 means the review is truly gone; drop
				// that id. Any other (possibly transient) error keeps the id so a
				// later reconnect retries.
				if (typeof e?.message === 'string' && e.message.includes('404')) {
					savePendingReviewIds(removePendingReviewId(loadPendingReviewIds(), id));
				}
			}
		}
	}

	onMount(() => {
		// Recover a paused review if the page was reloaded while the WS is open, and after a
		// WS reconnect.
		recoverPendingReviews();
		return onWsConnect(recoverPendingReviews);
	});
</script>

{#if review}
	<!-- svelte-ignore a11y_click_events_have_key_events -->
	<!-- svelte-ignore a11y_no_static_element_interactions -->
	<div
		class="fixed inset-0 z-50 flex items-center justify-center bg-black/50 backdrop-blur-sm"
		onclick={(e) => { if (e.target === e.currentTarget) decide('cancel'); }}
	>
		<div
			class="bg-card border-border mx-4 w-full max-w-lg overflow-hidden rounded-xl border shadow-2xl"
			role="dialog"
			tabindex="-1"
			aria-modal="true"
			aria-labelledby="confirm-apply-title"
			aria-describedby="confirm-apply-desc"
			use:focusTrap
		>
			<div class="border-border border-b p-5">
				<h2 id="confirm-apply-title" class="font-semibold">Confirm Auto Apply</h2>
				<p id="confirm-apply-desc" class="text-muted-foreground mt-1 text-xs">Review the filled fields before submitting.</p>
			</div>
			{#if review.note}
				<p class="mx-4 mt-3 rounded border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300" role="status">
					{review.note}
				</p>
			{/if}
			{#if review.screenshot}
				<div class="px-5 pt-4">
					<img
						src="data:image/png;base64,{review.screenshot}"
						alt="Form preview"
						class="border-border w-full max-h-48 rounded border object-cover"
					/>
				</div>
			{/if}
			{#if review.fields && Object.keys(review.fields).length > 0}
				<div class="px-5 pb-2 pt-4">
					<dl class="space-y-1">
						{#each Object.keys(review.fields) as k}
							<div class="flex items-center gap-2 text-xs">
								<dt class="text-muted-foreground w-28 flex-shrink-0">{k}</dt>
								<dd class="flex-1">
									<input
										bind:value={review.fields[k]}
										class="border-border bg-background focus:ring-ring w-full rounded border px-2 py-1 text-xs focus:outline-none focus:ring-1"
										aria-label={k}
									/>
								</dd>
							</div>
						{/each}
					</dl>
				</div>
			{/if}
			{#if decisionError}
				<p class="px-4 text-xs text-red-400" role="alert">{decisionError}</p>
			{/if}
			<div class="flex justify-end gap-2 p-4">
				<button
					onclick={() => decide('cancel')}
					disabled={deciding}
					class="border-border hover:bg-accent rounded-md border px-4 py-2 text-xs transition-colors disabled:opacity-50"
					>Cancel</button
				>
				<button
					onclick={() => decide('approve')}
					disabled={deciding}
					class="bg-primary text-primary-foreground hover:bg-primary/90 rounded-md px-4 py-2 text-xs transition-colors disabled:opacity-50"
					>{deciding ? 'Waiting for confirmation…' : 'Confirm Submit'}</button
				>
			</div>
		</div>
	</div>
{/if}
