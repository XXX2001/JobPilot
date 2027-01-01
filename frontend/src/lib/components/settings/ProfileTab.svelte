<script lang="ts">
	import { errorText } from '$lib/utils/formModel';
	import { onMount } from 'svelte';
	import { apiFetch } from '$lib/api';
	import { Button, Card, Field, Fold, Loading, Notice } from '$lib/components/ui';

	interface Profile {
		id: number;
		full_name: string;
		email: string;
		phone?: string;
		location?: string;
		linkedin_url?: string;
		driver_license?: string;
		mobility?: string;
		base_cv_path?: string;
		base_letter_path?: string;
		additional_info?: Record<string, unknown>;
		text_voice?: 'neutral' | 'feminine' | 'masculine' | null;
		write_below_b2?: boolean | null;
	}

	let { error = $bindable(''), successMsg = $bindable('') }: { error: string; successMsg: string } =
		$props();

	let saving = $state(false);

	let profileForm = $state({ full_name: '', email: '', phone: '', location: '', linkedin_url: '', driver_license: '', mobility: '', additional_info_json: '', text_voice: 'neutral' as 'neutral' | 'feminine' | 'masculine', write_below_b2: false });
	let answersOpen = $state(false);
	let profileLoading = $state(true);

	// Compile-test ("Test template") state
	let compileTesting = $state(false);
	let compileOk = $state<boolean | null>(null);
	let compileErrorLog = $state('');

	async function loadProfile() {
		profileLoading = true;
		try {
			const p = await apiFetch<Profile>('/api/settings/profile');
			profileForm = {
				full_name: p.full_name ?? '',
				email: p.email ?? '',
				phone: p.phone ?? '',
				location: p.location ?? '',
				linkedin_url: p.linkedin_url ?? '',
				driver_license: p.driver_license ?? '',
				mobility: p.mobility ?? '',
				additional_info_json: p.additional_info ? JSON.stringify(p.additional_info, null, 2) : '',
				text_voice: p.text_voice ?? 'neutral',
				write_below_b2: p.write_below_b2 ?? false
			};
		} catch {
			// profile may not exist yet
		} finally {
			profileLoading = false;
		}
	}

	async function saveProfile() {
		saving = true;
		error = '';
		successMsg = '';
		let additional_info: Record<string, unknown> | undefined;
		if (profileForm.additional_info_json.trim()) {
			try {
				additional_info = JSON.parse(profileForm.additional_info_json);
			} catch {
				error = 'Additional info is not valid JSON';
				answersOpen = true;
				saving = false;
				return;
			}
		}
		try {
			await apiFetch('/api/settings/profile', {
				method: 'PUT',
				body: JSON.stringify({
					full_name: profileForm.full_name,
					email: profileForm.email,
					phone: profileForm.phone || null,
					location: profileForm.location || null,
					linkedin_url: profileForm.linkedin_url || null,
					driver_license: profileForm.driver_license || null,
					mobility: profileForm.mobility || null,
					additional_info: additional_info ?? null,
					text_voice: profileForm.text_voice,
					write_below_b2: profileForm.write_below_b2
				})
			});
			successMsg = 'Profile saved.';
		} catch (e: any) {
			error = errorText(e);
		} finally {
			saving = false;
		}
	}

	async function testTemplate() {
		compileTesting = true;
		compileOk = null;
		compileErrorLog = '';
		try {
			const res = await apiFetch<{ ok: boolean; error_log: string | null }>(
				'/api/documents/compile-test',
				{ method: 'POST' }
			);
			compileOk = res.ok;
			compileErrorLog = res.error_log ?? '';
		} catch (e: any) {
			compileOk = false;
			compileErrorLog = errorText(e);
		} finally {
			compileTesting = false;
		}
	}

	onMount(() => {
		loadProfile();
	});
</script>

{#snippet text(key: 'full_name' | 'email' | 'phone' | 'location' | 'linkedin_url' | 'driver_license' | 'mobility', label: string, type: string, placeholder: string)}
	<Field {label} id={key}>
		{#snippet children(a)}
			<input {...a} {type} {placeholder} bind:value={profileForm[key]} class="field" />
		{/snippet}
	</Field>
{/snippet}

{#if profileLoading}
	<Card title="Personal Information"><Loading rows={5} /></Card>
{:else}
	<form onsubmit={(e) => { e.preventDefault(); saveProfile(); }}>
		<Card title="Personal Information">
			<p class="text-sm text-muted-foreground">Used to fill application forms.</p>
			<div class="grid grid-cols-1 gap-5 md:grid-cols-2">
				{@render text('full_name', 'Full name', 'text', 'Jean Dupont')}
				{@render text('email', 'Email address', 'email', 'jean@exemple.fr')}
				{@render text('phone', 'Phone number', 'tel', '+33 6 00 00 00 00')}
				{@render text('location', 'Location', 'text', 'Paris, France')}
				{@render text('linkedin_url', 'LinkedIn URL', 'url', 'https://www.linkedin.com/in/yourprofile')}
				{@render text('driver_license', 'Driver license', 'text', 'ex. B (voiture), A (moto)')}
				{@render text('mobility', 'Mobility / Relocation', 'text', 'ex. Île-de-France, ouvert à la mobilité')}
			</div>

			<Fold label="How texts are written">
				<div class="grid grid-cols-1 gap-5 md:grid-cols-2">
					<Field label="How written texts refer to you" id="text_voice" hint="For letters and answers JobPilot writes in a language that marks gender, such as French.">
						{#snippet children(a)}
							<select {...a} bind:value={profileForm.text_voice} class="field">
								<option value="neutral">Avoid gendered forms</option>
								<option value="feminine">Feminine</option>
								<option value="masculine">Masculine</option>
							</select>
						{/snippet}
					</Field>
					<div>
						<label class="flex min-h-11 items-center gap-3 text-sm font-medium" for="write_below_b2">
							<input id="write_below_b2" type="checkbox" bind:checked={profileForm.write_below_b2} class="check" aria-describedby="write_below_b2_help" />
							Write in the posting's language even below B2
						</label>
						<p id="write_below_b2_help" class="text-xs text-muted-foreground">Off: when your stored level in the posting's language is below B2, the text is in English if you have B2 there, else in the language of your CV, and it stays simple. Your levels are read from the answer "Languages and levels" and from your CV.</p>
					</div>
				</div>
			</Fold>

			<Fold label="Additional answers" bind:open={answersOpen}>
				<Field label="Additional answers" id="additional_info" hint="Answers to common application questions, as JSON.">
					{#snippet children(a)}
						<textarea {...a} rows={5} bind:value={profileForm.additional_info_json} placeholder={'{ "visa_required": "no" }'} class="field font-mono"></textarea>
					{/snippet}
				</Field>
			</Fold>

			{#if compileOk === true}
				<Notice kind="good">Template compiles.</Notice>
			{:else if compileOk === false}
				<Notice kind="bad">Template failed to compile</Notice>
				{#if compileErrorLog}
					<Fold><pre class="max-h-64 overflow-auto whitespace-pre-wrap break-words font-mono text-xs">{compileErrorLog}</pre></Fold>
				{/if}
			{/if}

			<div class="flex flex-wrap gap-2.5">
				<Button type="submit" kind="primary" disabled={saving}>{saving ? 'Saving Profile...' : 'Save Profile'}</Button>
				<Button onclick={testTemplate} disabled={compileTesting}>{compileTesting ? 'Testing template...' : 'Test template'}</Button>
			</div>
		</Card>
	</form>
{/if}
