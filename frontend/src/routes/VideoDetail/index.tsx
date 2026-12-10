import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react'
import { Link, useNavigate, useParams } from 'react-router-dom'
import { ApiError, getVideo, listVideos } from '../../lib/api'
import type { VideoDetail as VideoDetailData, VideoSummary } from '../../lib/types'
import { hasMeasuredTimeline, narrationCaptions, wordCaptions } from '../../lib/captions'
import { copyVideoLink, downloadVideo, videoDraftRoute } from '../../lib/videoActions'
import { AiLoader } from '../../components/AiLoader/AiLoader'
import { Button, ButtonLink } from '../../components/Button/Button'
import { FeedbackWidget, SceneTools, Takeaways, Transcript, WrittenAnswer } from './Interactive'
import styles from './VideoDetail.module.css'

type FillStyle = CSSProperties & { '--f': number }

const PLAYBACK_RATES = [1, 1.25, 1.5, 2, 0.75] as const

function nextRate(rate: number) {
  const index = PLAYBACK_RATES.findIndex((value) => value === rate)
  return PLAYBACK_RATES[(index + 1) % PLAYBACK_RATES.length]
}

function formatTime(time: number) {
  return `${Math.floor(time / 60)}:${String(Math.floor(time % 60)).padStart(2, '0')}`
}

function relativeDate(value: string) {
  const days = Math.max(0, Math.floor((Date.now() - new Date(value).getTime()) / 86_400_000))
  if (days === 0) return 'today'
  if (days === 1) return 'yesterday'
  return `${days} days ago`
}

export function VideoDetail() {
  const { id = '' } = useParams()
  const navigate = useNavigate()
  const videoRef = useRef<HTMLVideoElement>(null)
  const railRef = useRef<HTMLDivElement>(null)
  const railWrapRef = useRef<HTMLDivElement>(null)
  const copyTimerRef = useRef<number | null>(null)
  // Playback position to restore after the media URL is refreshed.
  const resumeRef = useRef<{ time: number; play: boolean } | null>(null)
  const refreshedRef = useRef(false)
  const [video, setVideo] = useState<VideoDetailData | null>(null)
  const [upNext, setUpNext] = useState<VideoSummary[]>([])
  const [error, setError] = useState('')
  const [reloadKey, setReloadKey] = useState(0)
  const [playing, setPlaying] = useState(false)
  const [time, setTime] = useState(0)
  const [mediaDuration, setMediaDuration] = useState(0)
  const [mediaReady, setMediaReady] = useState(false)
  const [mediaError, setMediaError] = useState('')
  // Bumped for every reload so the player reloads even when the refreshed
  // URL is identical to the one that failed.
  const [mediaAttempt, setMediaAttempt] = useState(0)
  const [selectedScene, setSelectedScene] = useState(0)
  const [displayScene, setDisplayScene] = useState(0)
  const [swapping, setSwapping] = useState(false)
  const [linkedScene, setLinkedScene] = useState<number | null>(null)
  const [copied, setCopied] = useState(false)
  const [exporting, setExporting] = useState(false)
  const [actionError, setActionError] = useState('')
  const [captionsOn, setCaptionsOn] = useState(false)
  const [rate, setRate] = useState<number>(1)

  // The video itself is the only required request. The "Up next" row is a
  // separate, optional request whose failure never hides the player.
  useEffect(() => {
    let current = true
    setVideo(null)
    setError('')
    setMediaReady(false)
    setMediaError('')
    refreshedRef.current = false
    resumeRef.current = null
    getVideo(id)
      .then((detail) => { if (current) setVideo(detail) })
      .catch((reason: unknown) => {
        if (current) setError(reason instanceof Error ? reason.message : 'Unable to load this video.')
      })
    return () => { current = false }
  }, [id, reloadKey])

  useEffect(() => {
    const controller = new AbortController()
    listVideos({ limit: 5 }, controller.signal)
      .then((page) => setUpNext(page.videos.filter((item) => item.id !== id && item.status === 'ready').slice(0, 4)))
      .catch(() => { if (!controller.signal.aborted) setUpNext([]) })
    return () => controller.abort()
  }, [id])

  const scenes = useMemo(() => video?.scenes ?? [], [video?.scenes])
  const timed = hasMeasuredTimeline(scenes)
  const duration = mediaDuration || video?.durationSec || 1
  const sceneCount = scenes.length || 1
  const playingScene = timed
    ? Math.max(0, scenes.reduce((found, item, index) => ((item.startSec ?? 0) <= time + 0.01 ? index : found), 0))
    : selectedScene
  const scene = Math.min(sceneCount - 1, playingScene)
  const currentStart = timed ? scenes[scene]?.startSec ?? 0 : 0
  const currentLength = timed ? scenes[scene]?.durationSec ?? 1 : duration
  const inScene = timed ? Math.max(0, Math.min(1, (time - currentStart) / currentLength)) : 0

  const captionsUrl = useMemo(() => {
    if (!video || video.captionsBurnedIn) return ''
    // Answer-first videos carry the narrator's word timings: captions follow
    // the voice word for word, with the same line breaks as burnt-in captions.
    const timedWords = video.transcript?.some((scene) => scene.lines?.length)
    const vtt = timedWords ? wordCaptions(video.transcript ?? []) : narrationCaptions(video.scenes)
    return vtt ? URL.createObjectURL(new Blob([vtt], { type: 'text/vtt' })) : ''
  }, [video])
  useEffect(() => () => { if (captionsUrl) URL.revokeObjectURL(captionsUrl) }, [captionsUrl])

  useEffect(() => {
    const track = videoRef.current?.textTracks[0]
    if (track) track.mode = captionsOn ? 'showing' : 'hidden'
  }, [captionsOn, captionsUrl, mediaReady])

  useEffect(() => {
    if (videoRef.current) videoRef.current.playbackRate = rate
  }, [rate, mediaReady])

  useEffect(() => {
    if (scene === displayScene || !video) return
    setSwapping(true)
    const timer = window.setTimeout(() => {
      setDisplayScene(scene)
      setSwapping(false)
    }, 200)
    return () => window.clearTimeout(timer)
  }, [displayScene, scene, video])

  useEffect(() => {
    const rail = railRef.current
    const active = rail?.querySelector<HTMLElement>(`[data-scene="${scene}"]`)
    if (!rail || !active) return
    rail.scrollTo({
      left: active.offsetLeft - rail.clientWidth / 2 + active.offsetWidth / 2,
      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
    })
  }, [scene])

  useEffect(() => () => {
    if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current)
  }, [])

  // A failed media request (for example an expired signed URL) fetches a
  // fresh URL once and resumes where playback stopped; a second failure
  // shows a retry instead of an endless spinner.
  const handleMediaError = useCallback(() => {
    const player = videoRef.current
    if (!refreshedRef.current) {
      refreshedRef.current = true
      resumeRef.current = { time: player?.currentTime ?? 0, play: Boolean(player && !player.paused) }
      getVideo(id)
        .then((fresh) => {
          setMediaReady(false)
          setVideo((current) => current ? { ...current, videoUrl: fresh.videoUrl, posterUrl: fresh.posterUrl ?? current.posterUrl } : fresh)
          setPlaying(false)
          setMediaAttempt((attempt) => attempt + 1)
        })
        .catch(() => setMediaError('The video could not be loaded.'))
      return
    }
    setMediaError('The video could not be loaded.')
  }, [id])

  const handleLoadedMetadata = (player: HTMLVideoElement) => {
    setMediaReady(true)
    setMediaError('')
    setMediaDuration(Number.isFinite(player.duration) ? player.duration : 0)
    player.playbackRate = rate
    const resume = resumeRef.current
    if (resume) {
      resumeRef.current = null
      player.currentTime = resume.time
      if (resume.play) void player.play().catch(() => undefined)
    }
  }

  const retryMedia = () => {
    refreshedRef.current = false
    setMediaError('')
    setMediaReady(false)
    resumeRef.current = { time: videoRef.current?.currentTime ?? time, play: false }
    getVideo(id)
      .then((fresh) => {
        setVideo((current) => current ? { ...current, videoUrl: fresh.videoUrl } : fresh)
        setPlaying(false)
        setMediaAttempt((attempt) => attempt + 1)
      })
      .catch((reason: unknown) => setMediaError(reason instanceof Error ? reason.message : 'The video could not be loaded.'))
  }

  const selected = video?.scenes[Math.min(displayScene, Math.max(0, sceneCount - 1))]
  const poster = video?.posterUrl || video?.scenes.find((item) => item.imageUrl)?.imageUrl
  const detailsJson = useMemo(() => video ? JSON.stringify({
    id: video.id,
    audience: video.audience,
    style: video.style,
    duration_seconds: video.durationSec,
    scenes: video.scenes.length,
    video_url: video.videoUrl,
  }, null, 2) : '', [video])

  // Chapters seek to each scene's measured start. Without measured timings
  // a scene can still be selected to read it, but nothing is guessed.
  const selectScene = (index: number) => {
    setSelectedScene(index)
    const start = scenes[index]?.startSec
    if (!timed || start === undefined || !videoRef.current) return
    videoRef.current.currentTime = start
    setTime(start)
  }

  const seekTo = (seconds: number) => {
    const player = videoRef.current
    if (!player) return
    player.currentTime = seconds
    setTime(seconds)
    if (player.paused) void player.play().catch(() => undefined)
  }

  // After "Explain this part simpler" the video is rebuilt: load the new
  // version and continue from the start of the scene that changed.
  const reloadAfterRedo = useCallback((sceneIndex: number) => {
    getVideo(id)
      .then((fresh) => {
        resumeRef.current = { time: fresh.scenes[sceneIndex]?.startSec ?? 0, play: false }
        refreshedRef.current = false
        setMediaReady(false)
        setVideo(fresh)
        setPlaying(false)
        setMediaAttempt((attempt) => attempt + 1)
      })
      .catch(() => setActionError('The updated video could not be loaded. Refresh the page to see it.'))
  }, [id])

  const changeRate = (value: number) => {
    setRate(value)
    if (videoRef.current) videoRef.current.playbackRate = value
  }

  const togglePlayback = () => {
    const player = videoRef.current
    if (!player) return
    if (player.paused) void player.play().catch(() => undefined)
    else player.pause()
  }

  const selectCoverageScene = (index: number) => {
    selectScene(index)
    railWrapRef.current?.scrollIntoView({
      behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
      block: 'center',
    })
  }

  const copyLink = async () => {
    setActionError('')
    try {
      await copyVideoLink(id)
      setCopied(true)
      if (copyTimerRef.current !== null) window.clearTimeout(copyTimerRef.current)
      copyTimerRef.current = window.setTimeout(() => setCopied(false), 1600)
    } catch {
      setActionError('Could not copy the link.')
    }
  }

  const exportMp4 = async () => {
    setActionError('')
    setExporting(true)
    try {
      await downloadVideo(id)
    } catch (reason) {
      setActionError(reason instanceof ApiError
        ? reason.message
        : 'Could not start the download. Please try again.')
    } finally {
      setExporting(false)
    }
  }

  // Edit and Duplicate open Studio with every original input: prompt,
  // audience, duration, style and the attached document.
  const openDraft = async () => {
    if (!video) return
    setActionError('')
    try {
      navigate(await videoDraftRoute(video))
    } catch {
      setActionError('Could not open this video in Studio.')
    }
  }

  if (error) return (
    <section className={`shell ${styles.state}`} aria-label="Video detail error">
      <div>
        <div className="eyebrow">Unable to load video</div><h1>{error}</h1>
        <div className={styles['state-actions']}>
          <Button className={styles['btn-primary']} onClick={() => setReloadKey((key) => key + 1)}>Try again</Button>
          <ButtonLink className={styles['btn-ghost']} to="/app/videos" variant="ghost">Back to library</ButtonLink>
        </div>
      </div>
    </section>
  )

  if (!video) return (
    <section className={`shell ${styles.state}`} aria-label="Loading video" aria-busy="true">
      <AiLoader label="Loading" size={112} />
    </section>
  )

  return (
    <section aria-label="Video detail">
      <div className={`shell ${styles['vd-top']}`}>
        <Link className={styles.back} to="/app/videos">← My videos</Link>
        <div className={styles['vd-metarow']}>
          <span className={styles.mchip}>{video.audience}</span>
          <span className={`${styles.mchip} mono`}>{formatTime(video.durationSec)}</span>
          <span className={styles.mchip}>{video.scenes.length} scenes</span>
          <span className={styles.mchip}>{video.style}</span>
        </div>
        <h1>{video.title}</h1>
        <p className={styles.desc}>{video.description}</p>

        <div className={styles.player}>
          {!poster && <div className={styles['poster-fallback']}><span>{video.title}</span></div>}
          <video
            className={styles['video-element']}
            key={mediaAttempt}
            data-testid="video-player"
            onDurationChange={(event) => setMediaDuration(Number.isFinite(event.currentTarget.duration) ? event.currentTarget.duration : 0)}
            onEnded={() => setPlaying(false)}
            onError={handleMediaError}
            onLoadedMetadata={(event) => handleLoadedMetadata(event.currentTarget)}
            onPause={() => setPlaying(false)}
            onPlay={() => setPlaying(true)}
            onRateChange={(event) => setRate(event.currentTarget.playbackRate)}
            onTimeUpdate={(event) => setTime(event.currentTarget.currentTime)}
            playsInline
            poster={poster}
            preload="metadata"
            ref={videoRef}
            src={video.videoUrl}
          >
            {captionsUrl && <track default={false} kind="captions" label="English" src={captionsUrl} srcLang="en" />}
          </video>
          {!mediaReady && !mediaError && <div className={styles['player-loading']}><AiLoader label="Loading" size={112} /></div>}
          {mediaError && (
            <div className={styles['player-error']} role="alert">
              <p>{mediaError}</p>
              <Button className={styles['btn-primary']} onClick={retryMedia}>Retry video</Button>
            </div>
          )}
          <div className={styles.pcontrols}>
            {timed
              ? (
                <div className={styles.chapters} aria-label="Video chapters" role="group">
                  {scenes.map((item, index) => (
                    <button aria-current={index === scene ? 'true' : undefined} aria-label={`Seek to scene ${index + 1} at ${formatTime(item.startSec ?? 0)}: ${item.title}`} className={styles.chapter} data-chapter={index + 1} data-start={item.startSec} key={`${item.index}-${item.title}`} onClick={() => selectScene(index)} style={{ '--f': index < scene ? 1 : index === scene ? inScene : 0, flexGrow: item.durationSec } as FillStyle} type="button" />
                  ))}
                </div>
              )
              : (
                <div aria-label="Playback progress" aria-valuemax={Math.round(duration)} aria-valuemin={0} aria-valuenow={Math.round(time)} className={styles.chapters} role="progressbar">
                  <span className={styles.chapter} style={{ '--f': Math.min(1, time / duration) } as FillStyle} />
                </div>
              )}
            <div className={styles['pctl-row']}>
              <button aria-label={playing ? 'Pause' : 'Play'} className={styles.pbtn} onClick={togglePlayback} type="button">{playing ? '❚❚' : '▶'}</button>
              <span className={styles.ptime}>{formatTime(time)} / {formatTime(duration)}</span>
              <span className={styles.pnow}>{String(scene + 1).padStart(2, '0')} — {scenes[scene]?.title}</span>
              {video.captionsBurnedIn
                ? <button aria-label="Captions are part of this video" aria-pressed="true" className={styles.pbtn} disabled title="Captions are part of this video" type="button">CC</button>
                : <button aria-label={captionsUrl ? (captionsOn ? 'Hide captions' : 'Show captions') : 'Captions are unavailable for this video'} aria-pressed={captionsOn} className={styles.pbtn} disabled={!captionsUrl} onClick={() => setCaptionsOn((on) => !on)} title={captionsUrl ? undefined : 'Captions are unavailable for this video'} type="button">CC</button>}
              <button aria-label={`Playback speed ${rate}×. Change to ${nextRate(rate)}×`} className={`${styles.pbtn} ${styles.rate}`} onClick={() => changeRate(nextRate(rate))} type="button">{rate}×</button>
              <button aria-label="Fullscreen" className={styles.pbtn} onClick={() => void videoRef.current?.requestFullscreen()} type="button">⛶</button>
            </div>
          </div>
        </div>

        {Boolean(video.visualWarnings?.length) && (
          <div className={styles['quality-note']} role="note">
            <b>Quality check</b>
            <ul>
              {video.visualWarnings?.map((warning) => (
                <li key={warning.code}>
                  {warning.message}
                  {warning.scene_ids.length > 0 && <> (scene{warning.scene_ids.length > 1 ? 's' : ''} {warning.scene_ids.join(', ')})</>}
                </li>
              ))}
            </ul>
          </div>
        )}

        {video.interactive && (
          <SceneTools
            limit={video.sceneRedo?.limit ?? 3}
            onRedone={reloadAfterRedo}
            sceneIndex={scenes[scene]?.index ?? scene}
            sceneTitle={scenes[scene]?.title ?? ''}
            used={video.sceneRedosUsed ?? 0}
            videoId={video.id}
          />
        )}

        <div className={styles['vd-actions']}>
          <Button className={styles['btn-ghost']} onClick={() => void openDraft()} variant="ghost">↺ Edit &amp; regenerate</Button>
          <Button className={styles['btn-ghost']} onClick={() => void openDraft()} variant="ghost">⧉ Duplicate</Button>
          <div className={styles.right}>
            <Button className={`${styles['btn-ghost']} ${copied ? styles.copied : ''}`} onClick={() => void copyLink()} variant="ghost">{copied ? '✓ Copied' : '⇗ Copy link'}</Button>
            <Button arrow className={styles['btn-primary']} disabled={exporting} onClick={() => void exportMp4()}>{exporting ? 'Preparing download…' : 'Export MP4'}</Button>
          </div>
        </div>
        {actionError && <p className={styles['export-error']} role="alert">{actionError}</p>}

        {video.interactive && (
          <>
            <Takeaways items={video.takeaways ?? []} />
            <WrittenAnswer markdown={video.answer?.markdown} />
            <Transcript onSeek={seekTo} time={time} transcript={video.transcript ?? []} />
            <FeedbackWidget initial={video.feedback} videoId={video.id} />
          </>
        )}

        <div className={styles['scenes-section']}>
          <div className={styles['sec-head']}><h2>Scenes</h2><p className="mono">{video.scenes.length} chapters</p></div>
          <div className={styles['rail-wrap']} ref={railWrapRef}>
            <div className={styles.rail} ref={railRef}>
              {video.scenes.map((item, index) => (
                <button className={[styles.scene,index === scene ? styles.on : '',index === linkedScene ? styles.linked : ''].filter(Boolean).join(' ')} data-scene={index} key={`${item.index}-${item.title}`} onClick={() => selectScene(index)} type="button">
                  <span className={styles.th}>{item.imageUrl ? <img alt="" src={item.imageUrl} /> : <span className={styles['scene-fallback']}>{item.title}</span>}</span>
                  <span className={styles.cap}><b>{String(index + 1).padStart(2, '0')}</b>{item.title}</span>
                  <span className={styles.sfill} style={{ width: index === scene ? `${inScene * 100}%` : 0 }} />
                </button>
              ))}
            </div>
          </div>

          {selected && <div className={`${styles.sel} ${swapping ? styles.swap : ''}`}><div className="eyebrow">Selected scene</div><h3>{String(displayScene + 1).padStart(2, '0')} — {selected.title}</h3><p>{selected.narration}</p></div>}

          <div className={styles['coverage-section']}>
            <h2>What this video covers</h2>
            <div className={styles.cov} onPointerLeave={() => setLinkedScene(null)}>
              {video.coverage.map((coverage, index) => {
                const mappedScene = Math.min(sceneCount - 1, Math.max(0, video.coverageSceneMap[index] ?? index))
                return <button key={`${index}-${coverage}`} onClick={() => selectCoverageScene(mappedScene)} onFocus={() => setLinkedScene(mappedScene)} onBlur={() => setLinkedScene(null)} onPointerEnter={() => setLinkedScene(mappedScene)} type="button"><svg className={styles.ck} viewBox="0 0 16 16" aria-hidden="true"><path d="M3 8.4 6.4 12 13 4" /></svg><span>{coverage}</span><span className={styles.jump}>scene {String(mappedScene + 1).padStart(2, '0')} →</span></button>
              })}
            </div>
          </div>

          <details className={styles.dev}><summary><span className={styles.chev}>›</span> Developer details</summary><div className={styles['dev-content']}><div className={styles['dev-content-inner']}><pre>{detailsJson}</pre></div></div></details>
        </div>
      </div>

      <div className={styles.upnext}><div className="shell"><div className={`eyebrow ${styles['upnext-label']}`}>Up next from your library</div><div className={styles.row}>
        {upNext.map((item) => <button className={styles.lcard} key={item.id} onClick={() => navigate(`/app/videos/${item.id}`)} type="button"><span className={styles.media}>{item.posterUrl ? <img alt="" src={item.posterUrl} /> : <span className={styles.fallback}><span className={styles.badge}>{item.audience}</span><span>{item.title}</span></span>}</span><span className={styles['card-body']}><strong>{item.title}</strong><span className={styles.meta}><span className="mono">{formatTime(item.durationSec)}</span> · {item.audience} · {relativeDate(item.createdAt)}</span></span></button>)}
      </div></div></div>
    </section>
  )
}
