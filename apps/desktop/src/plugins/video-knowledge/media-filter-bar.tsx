import { Button, Codicon, Input, Popover, PopoverContent, PopoverTrigger, useQuery } from '@hermes/plugin-sdk'
import { useEffect, useEffectEvent, useState } from 'react'

import { fetchMediaFilters } from './api'
import type { MediaFilters } from './types'

const platformNames: Record<string, string> = {
  bilibili: '哔哩哔哩', douyin: '抖音', douyu: '斗鱼', huya: '虎牙', local: '本地导入',
  twitch: 'Twitch', vimeo: 'Vimeo', weibo: '微博', xiaohongshu: '小红书', youtube: 'YouTube'
}

type FilterField = {
  key: 'month' | 'platform' | 'author'
  name: string
  all: string
  values?: string[]
}

function label(key: FilterField['key'], value: string) {
  if (key === 'author') {
    return value
  }

  if (key === 'platform') {
    return platformNames[value.toLowerCase()] ?? value
  }

  return value.replace('-', '年') + '月'
}

function FilterSelect({ field, value, onChange }: {
  field: FilterField
  value: string
  onChange: (next: string) => void
}) {
  const { key, name, all, values = [] } = field
  const display = (option: string) => option ? label(key, option) : all
  const [open, setOpen] = useState(false)
  const [search, setSearch] = useState('')
  const keyword = search.trim().toLowerCase()
  const matches = keyword ? values.filter(item => item.toLowerCase().includes(keyword)) : ['', ...values]

  const toggle = (next: boolean) => {
    setOpen(next)
    setSearch('')
  }

  const select = (next: string) => {
    toggle(false)

    if (next !== value) {
      onChange(next)
    }
  }

  return (
    <div className="grid min-w-0 gap-1.5">
      <span className="text-xs font-medium text-muted-foreground">{name}</span>
      <Popover onOpenChange={toggle} open={open}>
        <PopoverTrigger asChild>
          <Button
            aria-label={name}
            className="group h-8 w-full min-w-0 justify-between rounded-md border border-(--ui-stroke-secondary) bg-background px-2.5 text-xs font-normal shadow-none data-[state=open]:border-ring"
            size="sm"
            title={display(value)}
            variant="outline"
          >
            <span className="truncate">{display(value)}</span>
            <Codicon className="shrink-0 text-muted-foreground transition-transform group-data-[state=open]:rotate-180" name="chevron-down" size="0.8rem" />
          </Button>
        </PopoverTrigger>
        <PopoverContent
          align="start"
          aria-label={`选择${name}`}
          className="grid w-(--radix-popover-trigger-width) grid-cols-1 gap-1 p-1"
        >
          {key === 'author' && (
            <Input
              aria-label="搜索作者"
              className="h-7 text-xs"
              onChange={event => setSearch(event.target.value)}
              onKeyDown={event => {
                if (event.key === 'Enter' && !event.nativeEvent.isComposing && keyword && matches.length === 1) {
                  select(matches[0])
                }
              }}
              placeholder="输入作者关键词"
              type="search"
              value={search}
            />
          )}
          <div className="max-h-48 overflow-y-auto overscroll-contain" key={keyword}>
            {open && matches.map(option => (
              <button
                aria-pressed={value === option}
                className="flex h-8 w-full items-center justify-between gap-2 rounded px-2 text-left text-xs hover:bg-(--chrome-action-hover) aria-pressed:bg-(--ui-bg-quaternary) aria-pressed:font-medium"
                key={option}
                onClick={() => select(option)}
                title={display(option)}
                type="button"
              >
                <span className="truncate">{display(option)}</span>
                {value === option && <Codicon className="shrink-0" name="check" size="0.8rem" />}
              </button>
            ))}
            {keyword && !matches.length && (
              <p className="p-2 text-center text-xs text-muted-foreground">没有匹配的作者</p>
            )}
          </div>
        </PopoverContent>
      </Popover>
    </div>
  )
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

  const fields: FilterField[] = [
    { key: 'author', name: '作者', all: '全部作者', values: options.data?.authors },
    { key: 'month', name: '入库月份', all: '全部月份', values: options.data?.months },
    { key: 'platform', name: '来源平台', all: '全部平台', values: options.data?.platforms }
  ]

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
          <PopoverContent align="end" aria-label="筛选视频" className="grid w-60 gap-3 p-3">
            {options.isLoading ? <span className="text-xs">正在加载…</span> : options.isError ? (
              <Button onClick={() => void options.refetch()} size="xs">加载失败，点击重试</Button>
            ) : fields.map(field => (
              <FilterSelect
                field={field}
                key={field.key}
                onChange={next => onChange({ ...filters, [field.key]: next })}
                value={filters[field.key]}
              />
            ))}
          </PopoverContent>
        </Popover>
      </div>
      {fields.some(({ key }) => filters[key]) && (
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
