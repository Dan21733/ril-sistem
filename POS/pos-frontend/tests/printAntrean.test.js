import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import test from 'node:test'
import vm from 'node:vm'

/*
 * Antrean cetak (7 Des 2026): tablet yang lama tidak bisa mencetak menumpuk kertas; begitu printer
 * tersambung semuanya tercetak. Cetak ulang otomatis kini hanya untuk nota yang masih baru, dan
 * antrean bisa dibuang tanpa menyentuh notanya.
 */
async function loadRepository(rows) {
  const jobs = new Map(rows.map((r) => [r.job_id, { ...r }]))
  const print_jobs = {
    where: () => ({
      anyOf: (list) => ({ toArray: async () => [...jobs.values()].filter((j) => list.includes(j.status)) }),
      equals: (v) => ({ toArray: async () => [...jobs.values()].filter((j) => j.status === v) }),
    }),
    toArray: async () => [...jobs.values()],
    bulkDelete: async (keys) => { keys.forEach((k) => jobs.delete(k)) },
  }
  const db = { print_jobs }
  const context = vm.createContext({ console })
  const source = await readFile(new URL('../src/services/storage/printJobRepository.js', import.meta.url), 'utf8')
  const module = new vm.SourceTextModule(source, { context })
  await module.link(() => new vm.SyntheticModule(['db', 'default'], function () {
    this.setExport('db', db)
    this.setExport('default', db)
  }, { context }))
  await module.evaluate()
  return { repo: module.namespace, jobs }
}

const now = new Date('2026-12-07T04:00:00.000Z')
const menit = (m) => new Date(now.getTime() - m * 60000).toISOString()

test('cetak otomatis hanya nota baru; nota lama hanya kalau dipaksa', async () => {
  const { repo } = await loadRepository([
    { job_id: 'lama', status: 'pending', created_at: menit(60 * 24 * 14) },
    { job_id: 'lama-paksa', status: 'pending', created_at: menit(120), paksa: true },
    { job_id: 'baru', status: 'retryable', created_at: menit(3) },
  ])
  const ids = (await repo.listPrintJobsToPrint(10, now, { maxAgeMs: 15 * 60000 })).map((j) => j.job_id)
  assert.deepEqual(ids, ['lama-paksa', 'baru'])
  /* Tanpa batas umur perilaku lama tetap. */
  assert.equal((await repo.listPrintJobsToPrint(10, now)).length, 3)
})

test('buang antrean menghapus semua kertas yang belum keluar, yang sudah tercetak tetap', async () => {
  const { repo, jobs } = await loadRepository([
    { job_id: 'a', status: 'pending', created_at: menit(10) },
    { job_id: 'b', status: 'retryable', created_at: menit(5) },
    { job_id: 'c', status: 'printed', created_at: menit(1) },
  ])
  assert.equal(await repo.discardOutstandingPrintJobs(), 2)
  assert.deepEqual([...jobs.keys()], ['c'])
})
