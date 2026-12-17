import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import * as api from './api'
import { LibraryView } from './library'

vi.mock('./api')
vi.mock('./wiki', () => ({ WikiMediaStatus: () => null }))

afterEach(() => {
  cleanup()
  vi.resetAllMocks()
  vi.unstubAllGlobals()
})

function renderLibrary() {
  vi.mocked(api.fetchMediaPage).mockImplementation(async page => ({
    page, page_size: 50, total: 101,
    items: [{
      id: String(page), title: `视频页面${page}`, source_id: 'source', external_id: String(page),
      metadata: {}, assets: [], created_at: '', published_at: null, webpage_url: 'https://example.com',
      thumbnail_url: null, duration_seconds: null, author: null, description: null
    }]
  }))
  vi.mocked(api.fetchJobs).mockResolvedValue({ items: [] })
  vi.mocked(api.fetchKnowledge).mockResolvedValue([])
  vi.mocked(api.fetchPlayback).mockRejectedValue(new Error('offline'))
  vi.mocked(api.fetchTranscript).mockRejectedValue(new Error('offline'))
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(<QueryClientProvider client={client}><LibraryView onOpenWiki={vi.fn()} /></QueryClientProvider>)

  return client
}

it('browses beyond 100 videos and keeps question selections across pages', async () => {
  const client = renderLibrary()
  const first = within((await screen.findByText('101')).closest('aside')!)
  expect(first.getByText('101')).toBeTruthy()
  expect(first.getByText('上一页').closest('button')?.disabled).toBe(true)
  fireEvent.click(first.getByText('下一页'))
  await screen.findByText('2 / 3')
  fireEvent.click(screen.getByText('下一页'))
  await screen.findByText('3 / 3')
  expect(screen.getByText('下一页').closest('button')?.disabled).toBe(true)
  expect(screen.getByRole('heading', { name: '视频页面3' })).toBeTruthy()
  fireEvent.click(screen.getByText('问知识库'))
  const dialog = within(await screen.findByRole('dialog'))
  fireEvent.click(dialog.getByText('上一页'))
  await dialog.findByText('视频页面2')
  fireEvent.click(dialog.getByRole('checkbox'))
  await dialog.findByText('已选择 2 个视频')
  client.clear()
})

it('combines filters, resets pagination and removes tags independently', async () => {
  vi.stubGlobal('ResizeObserver', class {
    observe = vi.fn()
    unobserve = vi.fn()
    disconnect = vi.fn()
  })
  vi.mocked(api.fetchMediaFilters).mockResolvedValue({ months: ['2026-11'], platforms: ['bilibili'] })
  const client = renderLibrary()
  fireEvent.click(await screen.findByText('下一页'))
  await screen.findByText('2 / 3')
  const search = screen.getByLabelText('搜索视频标题或作者')
  fireEvent.change(search, { target: { value: ' 教程 ' } })
  await screen.findByText('1 / 3')
  expect(screen.getByLabelText('搜索视频标题或作者')).toBe(search)
  fireEvent.click(screen.getByLabelText('筛选视频'))
  fireEvent.change(await screen.findByLabelText('入库月份'), { target: { value: '2026-11' } })
  fireEvent.change(screen.getByLabelText('来源平台'), { target: { value: 'bilibili' } })
  await waitFor(() => expect(api.fetchMediaPage).toHaveBeenLastCalledWith(1, {
    keyword: '教程', month: '2026-11', platform: 'bilibili'
  }))
  fireEvent.keyDown(screen.getByLabelText('来源平台'), { key: 'Escape' })
  fireEvent.click(await screen.findByLabelText('移除2026年11月'))
  await waitFor(() => expect(api.fetchMediaPage).toHaveBeenLastCalledWith(1, {
    keyword: '教程', month: '', platform: 'bilibili'
  }))
  client.clear()
})
