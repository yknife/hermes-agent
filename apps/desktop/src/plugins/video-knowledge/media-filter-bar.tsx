import { Button, Codicon, Input, Popover, PopoverContent, PopoverTrigger, useQuery } from '@hermes/plugin-sdk'
import { useEffect, useEffectEvent, useState } from 'react'

import { fetchMediaFilters } from './api'
import type { MediaFilters } from './types'

const platformNames: Record<string, string> = {
  bilibili: '哔哩哔哩', douyin: '抖音', douyu: '斗鱼', huya: '虎牙', local: '本地导入',
  twitch: 'Twitch', vimeo: 'Vimeo', weibo: '微博', xiaohongshu: '小红书', youtube: 'YouTube'
}

function label(key: 'month' | 'platform', value: string) {
  if (key === 'platform') {
    return platformNames[value.toLowerCase()] ?? value
  }

  return value.replace('-', '年') + '月'
}

export function MediaFilterBar({ filters, onChange }: {
  filters: MediaFilters
  onChange: (next: MediaFilters) => void
}) {
  const [open, setOpen] = useState(false)
  const [input, setInput] = useState(filters.keyword)

  const options = useQuery({
    enabled: open,
    queryKey: ['video-knowledge', 'media-filters'],
    queryFn: fetchMediaFilters
  })

  const commitKeyword = useEffectEvent((keyword: string) => onChange({ ...filters, keyword }))

  useEffect(() => {
    const keyword = input.trim()

    if (keyword === filters.keyword) {
      return
    }

    const timer = window.setTimeout(() => commitKeyword(keyword), keyword ? 300 : 0)

    return () => window.clearTimeout(timer)
  }, [input, filters.keyword])

  const fields = [
    { key: 'month', name: '入库月份', all: '全部月份', values: options.data?.months },
    { key: 'platform', name: '来源平台', all: '全部平台', values: options.data?.platforms }
  ] as const

  return (
    <div className="shrink-0 space-y-2 px-3 pb-2">
      <div className="flex items-center gap-1">
        <Input
          aria-label="搜索视频标题或作者"
          className="h-7 min-w-0 flex-1 text-xs"
          maxLength={200}
          onChange={event => setInput(event.target.value)}
          placeholder="搜索标题或作者"
          type="search"
          value={input}
        />
        <Popover onOpenChange={setOpen} open={open}>
          <PopoverTrigger asChild>
            <Button aria-label="筛选视频" size="xs" title="筛选视频" variant="ghost">
              <Codicon name="filter" />
            </Button>
          </PopoverTrigger>
          <PopoverContent align="end" aria-label="筛选视频" className="w-56 space-y-3 p-3">
            {options.isLoading ? <span className="text-xs">正在加载…</span> : options.isError ? (
              <Button onClick={() => void options.refetch()} size="xs">加载失败，点击重试</Button>
            ) : fields.map(({ key, name, all, values }) => (
              <label className="block space-y-1 text-xs" key={key}>
                <span className="text-muted-foreground">{name}</span>
                <select
                  aria-label={name}
                  className="block w-full rounded border border-(--ui-stroke-secondary) bg-background p-1"
                  onChange={event => onChange({ ...filters, [key]: event.target.value })}
                  value={filters[key]}
                >
                  <option value="">{all}</option>
                  {values?.map(value => <option key={value} value={value}>{label(key, value)}</option>)}
                </select>
              </label>
            ))}
          </PopoverContent>
        </Popover>
      </div>
      {(filters.month || filters.platform) && (
        <div className="flex flex-wrap gap-1">
          {fields.map(({ key }) => filters[key] && (
            <Button
              aria-label={`移除${label(key, filters[key])}`}
              className="max-w-full"
              key={key}
              onClick={() => onChange({ ...filters, [key]: '' })}
              size="xs"
              variant="outline"
            >
              <span className="truncate">{label(key, filters[key])}</span>
              <Codicon name="close" />
            </Button>
          ))}
        </div>
      )}
    </div>
  )
}
