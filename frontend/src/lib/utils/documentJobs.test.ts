import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiFetch } from '$lib/api';
import { fileName, loadJobNames } from './documentJobs';

vi.mock('$lib/api', () => ({ apiFetch: vi.fn() }));
const fetched = vi.mocked(apiFetch);

const job = (title: string) => ({ title, company: 'Example Lab', location: 'Paris' });

describe('loadJobNames', () => {
	beforeEach(() => {
		fetched.mockReset();
	});

	it('asks for nothing without a match', async () => {
		expect((await loadJobNames([null, undefined])).size).toBe(0);
		expect(fetched).not.toHaveBeenCalled();
	});

	it('names from the two lists, asks alone for the rest and leaves out the unreadable', async () => {
		fetched.mockImplementation(async (path: string) => {
			if (path.startsWith('/api/applications'))
				return { applications: [{ job_match_id: 1, job_title: 'Analyst', company: 'Example Lab' }] };
			if (path === '/api/queue') return { matches: [{ id: 2, job: job('Chemist') }] };
			if (path === '/api/queue/3') return { id: 3, job: job('Technician') };
			throw new Error('gone');
		});
		const names = await loadJobNames([1, 2, 3, 4]);
		expect(names.get(1)).toEqual({ title: 'Analyst', employer: 'Example Lab' });
		expect(names.get(2)).toEqual({ title: 'Chemist', employer: 'Example Lab, Paris' });
		expect(names.get(3)?.title).toBe('Technician');
		expect(names.has(4)).toBe(false);
		expect(fetched).toHaveBeenCalledTimes(4);
	});
});

describe('fileName', () => {
	it('drops the folders', () => {
		expect(fileName('templates/cv.tex')).toBe('cv.tex');
	});
});
