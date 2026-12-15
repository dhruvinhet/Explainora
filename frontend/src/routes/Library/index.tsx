import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
} from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { deleteVideo, listVideos, subscribeJob } from '../../lib/api'
import type { LibrarySort, VideoSummary } from '../../lib/types'
import { copyVideoLink, downloadVideo, videoDraftRoute } from '../../lib/videoActions'
import { PencilLoader } from '../../components/ui/PencilLoader'
import { Button } from '../../components/Button/Button'
import { ConfirmDialog } from '../../components/ConfirmDialog/ConfirmDialog'
import { Menu } from '../../components/Menu/Menu'
import styles from './Library.module.css'

const FILTERS = ['All', 'Beginner', 'Intermediate', 'Developer'] as const
type Filter = typeof FILTERS[number]

const SORTS: { value: LibrarySort; label: string }[] = [
  { value: 'newest', label: 'Newest' },
  { value: 'oldest', label: 'Oldest' },
  { value: 'title', label: 'Title A–Z' },
  { value: 'duration', label: 'Longest' },
]

const PAGE_SIZE = 24
const SEARCH_DEBOUNCE_MS = 250

function formatDuration(seconds: number) {
  return `${Math.floor(seconds / 60)}:${String(Math.round(seconds % 60)).padStart(2, '0')}`
}

function relativeDate(createdAt: string) {
  const elapsedDays = Math.max(0, Math.floor((Date.now() - Date.parse(createdAt)) / 86_400_000))
  if (elapsedDays === 0) return 'Today'
  if (elapsedDays === 1) return 'Yesterday'
  return `${elapsedDays} days ago`
}

function titleAudience(audience: string) {
  return audience ? `${audience[0].toUpperCase()}${audience.slice(1)}` : 'Beginner'
}

interface LibraryFilterProps {
  value: Filter
  onChange: (filter: Filter) => void
}

function LibraryFilter({ value, onChange }: LibraryFilterProps) {
  const rootRef = useRef<HTMLDivElement>(null)
  const buttonRefs = useRef<Array<HTMLButtonElement | null>>([])
  const [pillStyle, setPillStyle] = useState<CSSProperties>({})

  const movePill = useCallback(() => {
    const index = FILTERS.indexOf(value)
    const selected = buttonRefs.current[index]
    if (!selected) return
    setPillStyle({ width: selected.offsetWidth, transform: `translateX(${selected.offsetLeft - 3}px)` })
  }, [value])

  useLayoutEffect(() => {
    const timer = window.setTimeout(movePill, 80)
    return () => window.clearTimeout(timer)
  }, [movePill])

  useEffect(() => {
    const root = rootRef.current
    if (!root) return
    const observer = new ResizeObserver(movePill)
    observer.observe(root)
    return () => observer.disconnect()
  }, [movePill])

  return (
    <div aria-label="Filter videos by audience" className={styles.fchips} ref={rootRef} role="group">
      <span className={styles.pill} style={pillStyle} />
      {FILTERS.map((filter, index) => (
        <button aria-pressed={filter === value} key={filter} onClick={() => onChange(filter)} ref={(element) => { buttonRefs.current[index] = element }} type="button">{filter}</button>
      ))}
    </div>
  )
}

function Poster({ title, audience, url }: { title: string; audience: string; url?: string }) {
  const [loaded, setLoaded] = useState(false)
  if (!url) {
    return <div className={styles.fallback}><span className={styles.badge}>{titleAudience(audience)}</span><p>{title}</p></div>
  }
  return (
    <>
      <img alt="" onLoad={() => setLoaded(true)} src={url} />
      <div className={`${styles.skel} ${loaded ? styles.gone : ''}`}><div className={styles.shimmer} /></div>
    </>
  )
}

/**
 * Live progress of a render listed in the library, from the same job status
 * the progress page polls, shown the same way (at least 3% until done). The
 * list is reloaded once the render ends so the finished video replaces it.
 */
function useJobProgress(id: string, listed: number, onEnded: () => void) {
  const [percent, setPercent] = useState(listed)
  const onEndedRef = useRef(onEnded)
  onEndedRef.current = onEnded

  useEffect(() => subscribeJob(id, (job) => {
    setPercent(job.status === 'done' ? 100 : job.percent)
    if (job.status !== 'queued' && job.status !== 'running') onEndedRef.current()
  }), [id])

  return Math.max(3, Math.round(percent))
}

function GeneratingCard({ video, onEnded }: { video: VideoSummary; onEnded: () => void }) {
  const progress = useJobProgress(video.id, video.progressPercent ?? 0, onEnded)
  return (
    <article className={`${styles.lcard} ${styles.working}`}>
      <Link aria-label={`${video.title} (generating, ${progress}%)`} className={styles['card-link']} to={`/app/create?job=${encodeURIComponent(video.id)}`}>
        <div className={styles.media}>
          <div className={styles['working-media']}><PencilLoader label="Generating" progress={progress} size={76} /><div className={styles['working-copy']}>Creating your explanation</div></div>
          <span aria-label={`${progress}% complete`} aria-valuemax={100} aria-valuemin={0} aria-valuenow={progress} className={styles['card-progress']} role="progressbar" style={{ '--p': progress / 100 } as CSSProperties} />
        </div>
        <div className={styles.body}>
          <h3>{video.title}</h3>
          <div className={styles.meta}>
            <span className={styles['live-tag']}><i />Generating</span>
            <span className="mono">{formatDuration(video.durationSec)}</span> · {titleAudience(video.audience)} · {relativeDate(video.createdAt)}
          </div>
        </div>
      </Link>
    </article>
  )
}

export function Library() {
  const navigate = useNavigate()
  const searchRef = useRef<HTMLInputElement>(null)
  const [videos, setVideos] = useState<VideoSummary[]>([])
  const [total, setTotal] = useState(0)
  const [nextOffset, setNextOffset] = useState<number | null>(null)
  const [loading, setLoading] = useState(true)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [query, setQuery] = useState('')
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState<Filter>('All')
  const [sort, setSort] = useState<LibrarySort>('newest')
  const [reloadKey, setReloadKey] = useState(0)
  const [pendingDelete, setPendingDelete] = useState<VideoSummary | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [deleteError, setDeleteError] = useState('')
  const noticeTimer = useRef<number | null>(null)

  // The server filters, sorts and pages; the search box is debounced.
  useEffect(() => {
    const timer = window.setTimeout(() => setSearch(query.trim()), SEARCH_DEBOUNCE_MS)
    return () => window.clearTimeout(timer)
  }, [query])

  const libraryQuery = useCallback((offset: number) => ({
    limit: PAGE_SIZE,
    offset,
    sort,
    q: search,
    audience: filter === 'All' ? undefined : filter.toLowerCase(),
  }), [filter, search, sort])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setError('')
    listVideos(libraryQuery(0), controller.signal)
      .then((page) => {
        setVideos(page.videos)
        setTotal(page.total)
        setNextOffset(page.nextOffset)
      })
      .catch((loadError: unknown) => {
        if (controller.signal.aborted) return
        setError(loadError instanceof Error ? loadError.message : 'Could not load your videos.')
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    return () => controller.abort()
  }, [libraryQuery, reloadKey])

  const loadMore = async () => {
    if (nextOffset === null || loadingMore) return
    setLoadingMore(true)
    try {
      const page = await listVideos(libraryQuery(nextOffset))
      setVideos((current) => {
        const seen = new Set(current.map((video) => video.id))
        return [...current, ...page.videos.filter((video) => !seen.has(video.id))]
      })
      setTotal(page.total)
      setNextOffset(page.nextOffset)
    } catch (loadError) {
      setError(loadError instanceof Error ? loadError.message : 'Could not load more videos.')
    } finally {
      setLoadingMore(false)
    }
  }

  useEffect(() => {
    const focusSearch = (event: globalThis.KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== 'k') return
      event.preventDefault()
      searchRef.current?.focus()
    }
    window.addEventListener('keydown', focusSearch)
    return () => window.removeEventListener('keydown', focusSearch)
  }, [])

  useEffect(() => () => {
    if (noticeTimer.current !== null) window.clearTimeout(noticeTimer.current)
  }, [])

  const announce = (message: string) => {
    setNotice(message)
    if (noticeTimer.current !== null) window.clearTimeout(noticeTimer.current)
    noticeTimer.current = window.setTimeout(() => setNotice(''), 2400)
  }

  const runAction = async (action: () => Promise<void>, failure: string) => {
    try {
      await action()
    } catch (actionError) {
      announce(actionError instanceof Error ? actionError.message : failure)
    }
  }

  const askDelete = (video: VideoSummary) => {
    setDeleteError('')
    setPendingDelete(video)
  }

  const confirmDelete = async () => {
    if (!pendingDelete || deleting) return
    setDeleting(true)
    setDeleteError('')
    try {
      await deleteVideo(pendingDelete.id)
      const removed = pendingDelete.id
      setVideos((current) => current.filter((video) => video.id !== removed))
      setTotal((count) => Math.max(0, count - 1))
      setNextOffset((offset) => (offset === null ? null : Math.max(0, offset - 1)))
      setPendingDelete(null)
      announce('Video deleted')
    } catch (deleteFailure) {
      setDeleteError(deleteFailure instanceof Error ? deleteFailure.message : 'The video could not be deleted.')
    } finally {
      setDeleting(false)
    }
  }

  const clearSearch = () => {
    setQuery('')
    setSearch('')
    setFilter('All')
    searchRef.current?.focus()
  }

  const filtering = Boolean(search) || filter !== 'All'
  const sortLabel = SORTS.find((option) => option.value === sort)?.label ?? 'Newest'

  return (
    <section aria-label="Video library">
      <div className="shell">
        <div className={styles['lib-head']}>
          <div><div className="eyebrow">Your library</div><h1>My videos <em className="num">· {total}</em></h1></div>
          <Button className={styles['btn-primary']} onClick={() => navigate('/app')}>＋ New video</Button>
        </div>

        <div className={styles.toolbar}>
          <label className={styles.search}>
            <span className={styles['search-icon']}>⌕</span>
            <input aria-label="Search explanations" onChange={(event) => setQuery(event.target.value)} placeholder="Search explanations…" ref={searchRef} type="search" value={query} />
            <span className={styles.kbd}>⌘K</span>
          </label>
          <LibraryFilter value={filter} onChange={setFilter} />
          <div className={styles.sortwrap}>
            <Menu
              buttonClassName={styles.sortsel}
              items={SORTS.map((option) => ({
                label: option.label,
                checked: option.value === sort,
                onSelect: () => setSort(option.value),
              }))}
              label={`Sort videos: ${sortLabel}`}
            >
              {sortLabel} <span aria-hidden="true" className={styles['sort-arrow']}>▾</span>
            </Menu>
          </div>
        </div>

        {error && <div className={styles['library-error']} role="alert"><span>{error}</span><Button className={styles['btn-primary']} onClick={() => setReloadKey((key) => key + 1)}>Try again</Button></div>}
        <p aria-live="polite" className={styles.notice} role="status">{notice}</p>

        <div className={styles.grid}>
          {loading && Array.from({ length: 6 }, (_, index) => (
            <article className={styles.lcard} key={index} aria-hidden="true">
              <div className={styles.media}><div className={styles.skel}><div className={styles.shimmer} /></div></div>
              <div className={styles.body}><div className={styles['text-skeleton']} /><div className={styles['meta-skeleton']} /></div>
            </article>
          ))}

          {!loading && videos.map((video) => {
            if (video.status === 'generating') {
              return <GeneratingCard key={video.id} onEnded={() => setReloadKey((key) => key + 1)} video={video} />
            }
            const href = `/app/videos/${encodeURIComponent(video.id)}`
            return (
              <article className={styles.lcard} key={video.id}>
                <Link aria-label={video.title} className={styles['card-link']} to={href}>
                  <div className={styles.media}>
                    <Poster audience={video.audience} title={video.title} url={video.posterUrl} />
                  </div>
                  <div className={styles.body}>
                    <h3>{video.title}</h3>
                    <div className={styles.meta}>
                      <span className="mono">{formatDuration(video.durationSec)}</span> · {titleAudience(video.audience)} · {relativeDate(video.createdAt)}
                    </div>
                  </div>
                </Link>
                <div className={styles['menu-slot']}>
                  <Menu
                    buttonClassName={styles['menu-btn']}
                    items={[
                      { label: 'Open', onSelect: () => navigate(href) },
                      { label: 'Edit & regenerate', onSelect: () => void runAction(async () => navigate(await videoDraftRoute(video.id)), 'Could not open this video for editing.') },
                      { label: 'Duplicate', onSelect: () => void runAction(async () => navigate(await videoDraftRoute(video.id)), 'Could not duplicate this video.') },
                      { label: 'Download MP4', onSelect: () => void runAction(() => downloadVideo(video.id), 'Could not start the download.') },
                      { label: 'Copy link', onSelect: () => void runAction(async () => { await copyVideoLink(video.id); announce('Link copied') }, 'Could not copy the link.') },
                      { label: 'Delete', danger: true, onSelect: () => askDelete(video) },
                    ]}
                    label={`More options for ${video.title}`}
                  >
                    ⋯
                  </Menu>
                </div>
              </article>
            )
          })}

          {!loading && !error && videos.length === 0 && (
            filtering
              ? (
                <div className={styles.empty} role="status">
                  <p>No videos match {search ? <>“{search}”</> : 'this filter'}{filter !== 'All' ? <> for {filter} viewers</> : null}.</p>
                  <Button className={styles['btn-primary']} onClick={clearSearch}>Clear search and filters</Button>
                </div>
              )
              : <div className={styles.empty}>No videos yet. Start with any question or idea.</div>
          )}
        </div>

        <ConfirmDialog
          busy={deleting}
          busyLabel="Deleting…"
          confirmLabel="Delete video"
          error={deleteError}
          onCancel={() => setPendingDelete(null)}
          onConfirm={() => void confirmDelete()}
          open={pendingDelete !== null}
          title="Delete this video?"
        >
          <p>“{pendingDelete?.title}” will be removed from My videos.</p>
          <p>Deleting doesn’t give back a video from your plan’s usage.</p>
        </ConfirmDialog>

        {!loading && nextOffset !== null && (
          <div className={styles.more}>
            <Button className={styles['btn-primary']} disabled={loadingMore} onClick={() => void loadMore()}>
              {loadingMore ? 'Loading…' : `Show more videos (${Math.max(0, total - nextOffset)} more)`}
            </Button>
          </div>
        )}
      </div>
    </section>
  )
}
