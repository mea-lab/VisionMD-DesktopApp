// src/components/commons/VideoPlayer/VideoPlayer.jsx
import { useEffect, useRef, useState, useCallback } from 'react';
import VideoControls from './VideoControls';
import Slider from '@mui/material/Slider';
import VideoDrawer from './VideoDrawer';
import InteractiveOverlays from './InteractiveOverlays';
import usePSAngleEditor from './usePSAngleEditor';

const VideoPlayer = ({
  videoURL,
  videoRef,
  fps,
  frameCount,
  boundingBoxes,
  persons,
  setVideoReady,
  fileName,
  screen,
  selectedTask,
  tasks,
  setTasks,
  editTaskBoundingBox = false,
}) => {
  const [playbackError, setPlaybackError] = useState('');
  const [showPSHandBox, setShowPSHandBox] = useState(false);
  const editPSAngle = usePSAngleEditor(tasks, selectedTask, setTasks);
  useEffect(() => { setPlaybackError(''); }, [videoURL]);
  const [isPlaying, setIsPlaying] = useState(false);
  const [zoomLevel, setZoomLevel] = useState(1);
  const [panOffset, setPanOffset] = useState({ x: 0, y: 0 });
  const containerRef = useRef(null);
  const [containerSize, setContainerSize] = useState({ width: 0, height: 0 });
  const [isDragging, setIsDragging] = useState(false);
  const dragStartRef = useRef(null);
  const [videoDimensions, setVideoDimensions] = useState({ width: 0, height: 0 });
  const [frameInput, setFrameInput] = useState(0);
  const [isEditing, setIsEditing] = useState(false);
  const [currentFrame, setCurrentFrame] = useState(0);
  const [totalFrameCount, setTotalFrameCount] = useState(0);

  // Follow the presented picture; the playback clock can advance during stalls.
  const getFrameFromMediaTime = (time, rate) => {
    const index = Math.max(0, Math.round(time * rate));
    return frameCount > 0 ? Math.min(frameCount - 1, index) : index;
  };


  useEffect(() => {
    if (!isEditing) {
      setFrameInput(currentFrame);
    }
  }, [currentFrame, isEditing]);

  useEffect(() => {
    const video = videoRef.current;
    if (!video) return;
    let frameCallbackId;
    let cancelled = false;

    const updateFrameNumber = (_now, metadata) => {
      if (cancelled) return;
      const frameIdx = getFrameFromMediaTime(metadata.mediaTime, fps);
      setCurrentFrame(frameIdx);

      if (!cancelled) {
        frameCallbackId = video.requestVideoFrameCallback(updateFrameNumber);
      }
    };

    frameCallbackId = video.requestVideoFrameCallback(updateFrameNumber);
    return () => {
      cancelled = true;
      if (frameCallbackId != null && video.cancelVideoFrameCallback) {
        video.cancelVideoFrameCallback(frameCallbackId);
      }
    };
  }, [videoRef, videoURL, fps, frameCount]);

  // Observe the actual panel rather than only the browser window. Sidebars and
  // task panes can resize without emitting a window resize event.
  const updateContainerSize = useCallback(() => {
    if (containerRef.current) {
      const rect = containerRef.current.getBoundingClientRect();
      setContainerSize({ width: rect.width, height: rect.height });
    }
  }, []);

  useEffect(() => {
    updateContainerSize();
    if (!containerRef.current || !window.ResizeObserver) {
      window.addEventListener('resize', updateContainerSize);
      return () => window.removeEventListener('resize', updateContainerSize);
    }
    const observer = new ResizeObserver(updateContainerSize);
    observer.observe(containerRef.current);
    return () => observer.disconnect();
  }, [updateContainerSize]);

  // Clamp panOffset when container size or zoomLevel changes.
  useEffect(() => {
    if (containerSize.width && containerSize.height) {
      const maxOffsetX = ((zoomLevel - 1) * containerSize.width) / 2;
      const maxOffsetY = ((zoomLevel - 1) * containerSize.height) / 2;
      setPanOffset(prev => ({
        x: Math.max(-maxOffsetX, Math.min(prev.x, maxOffsetX)),
        y: Math.max(-maxOffsetY, Math.min(prev.y, maxOffsetY)),
      }));
    }
  }, [zoomLevel, containerSize]);

  // Keep playback clamped to the currently–selected task’s segment
  useEffect(() => {
    if (!videoRef.current || !tasks?.[selectedTask]) return;

    const vid = videoRef.current;
    const { start, end } = tasks[selectedTask];

    // Jump to the beginning of the segment once
    vid.currentTime = start + 1 / fps;
    setIsPlaying(!vid.paused);

    const handleUpdate = () => {
      if (vid.currentTime >= end - 0.05) {
        vid.pause();                      
        vid.currentTime = start;
        vid.play().catch(() => {});
      }
    };

    vid.addEventListener('timeupdate', handleUpdate);
    return () => vid.removeEventListener('timeupdate', handleUpdate);
  }, [selectedTask, videoRef]);

  const captureTotalFrameCount = () => {
    if (Number.isFinite(frameCount) && frameCount > 0) {
      setTotalFrameCount(frameCount);
      return;
    }
    const duration = videoRef.current?.duration;
    if (Number.isFinite(duration) && Number.isFinite(fps)) {
      // Capture once when the browser reads video metadata.  Do not derive
      // this during every render from a duration that media helpers can alter.
      setTotalFrameCount(Math.round(duration * fps));
    }
  };

  useEffect(() => {
    if (Number.isFinite(frameCount) && frameCount > 0) setTotalFrameCount(frameCount);
  }, [frameCount]);

  // Pointer events for panning.
  const handlePointerDown = (e) => {
    if (zoomLevel > 1) {
      setIsDragging(true);
      dragStartRef.current = {
        x: e.clientX,
        y: e.clientY,
        panOffset: { ...panOffset },
      };
      e.target.setPointerCapture(e.pointerId);
    }
  };

  const handlePointerMove = (e) => {
    if (!isDragging || !dragStartRef.current) return;
    const dx = e.clientX - dragStartRef.current.x;
    const dy = e.clientY - dragStartRef.current.y;
    let newX = dragStartRef.current.panOffset.x + dx;
    let newY = dragStartRef.current.panOffset.y + dy;
    const maxOffsetX = ((zoomLevel - 1) * containerSize.width) / 2;
    const maxOffsetY = ((zoomLevel - 1) * containerSize.height) / 2;
    newX = Math.max(-maxOffsetX, Math.min(newX, maxOffsetX));
    newY = Math.max(-maxOffsetY, Math.min(newY, maxOffsetY));
    setPanOffset({ x: newX, y: newY });
  };

  const handlePointerUp = (e) => {
    setIsDragging(false);
    dragStartRef.current = null;
    e.target.releasePointerCapture(e.pointerId);
  };

  // New zoom handler that preserves the effective translation.
  const handleZoomChange = (e, value) => {
    const newZoom = value;
    // Compute the effective translation relative to the current zoom.
    const effectiveTranslation = {
      x: panOffset.x / zoomLevel,
      y: panOffset.y / zoomLevel,
    };
    // Calculate new pan offset so that the same effective translation is maintained.
    let newPan = {
      x: effectiveTranslation.x * newZoom,
      y: effectiveTranslation.y * newZoom,
    };

    // Clamp newPan to the allowed range based on the container size and new zoom.
    if (containerSize.width && containerSize.height) {
      const maxOffsetX = ((newZoom - 1) * containerSize.width) / 2;
      const maxOffsetY = ((newZoom - 1) * containerSize.height) / 2;
      newPan.x = Math.max(-maxOffsetX, Math.min(newPan.x, maxOffsetX));
      newPan.y = Math.max(-maxOffsetY, Math.min(newPan.y, maxOffsetY));
    }

    setZoomLevel(newZoom);
    setPanOffset(newPan);
  };
  

  return (
    <div className="flex flex-col justify-center items-center bg-zinc-800 w-full h-full">
      {videoURL && (
        
        <div className="h-full w-full flex justify-around flex-col">
          {/* Start Header Section */}
          {videoRef?.current?.readyState >= 1 && (
          <div className="w-full flex flex-row items-center justify-around py-4">
            {/* Title */}
            <div className="flex items-center justify-center">
              <span className="text-lg font-semibold text-gray-100">{fileName}</span>
            </div>
            {screen === 'taskDetails' && /^Hand Pronation (Left|Right)$/.test(tasks?.[selectedTask]?.name || '') && (
              <label className="text-gray-100 flex items-center gap-2"><input type="checkbox" checked={showPSHandBox} onChange={e => setShowPSHandBox(e.target.checked)} /> Show hand box</label>
            )}
            {/* Frame Counter */}
            <div className="flex items-center space-x-1">
              <input
                className="w-24 text-center border border-zinc-700 bg-zinc-700 text-gray-100 rounded-lg px-2 py-1 focus:border-blue-500 focus:outline-none"
                type="text"
                value={frameInput}
                onChange={(e) => setFrameInput(e.target.value)}
                onFocus={() => setIsEditing(true)}
                onBlur={() => {
                  setIsEditing(false);
                  const newFrame = Math.max(0, Math.min(totalFrameCount - 1, Number(frameInput)));
                  if (!isNaN(newFrame) && videoRef.current) {
                    // Seek inside the frame: rounded FPS can otherwise put an
                    // exact-boundary seek a microsecond into the previous frame.
                    videoRef.current.currentTime = (newFrame + 0.5) / fps;
                    setCurrentFrame(newFrame);
                    setFrameInput(newFrame);
                  }
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') e.target.blur();
                }}
              />
              <span className="text-gray-100">/</span>
              <span className="text-gray-100">{totalFrameCount}</span>
            </div>
          </div>
          )}
          {/* End Header Section */}

          {playbackError && <div role="alert" className="bg-red-950 p-3 text-white">{playbackError}</div>}
          <div className="flex flex-row justify-evenly overflow-hidden relative py-2">
          <div className="flex flex-col w-[10vw]"></div>
          <div
              ref={containerRef}
              className="relative overflow-hidden rounded-lg"
              onPointerDown={handlePointerDown}
              onPointerMove={handlePointerMove}
              onPointerUp={handlePointerUp}
              onPointerLeave={handlePointerUp}
              style={{touchAction: 'none' }}
            >
              <video
                src={videoURL}
                key={videoURL}
                ref={videoRef}
                preload="auto"
                style={{
                  objectFit: 'contain',
                  width: '100%',
                  height: '100%',
                  opacity: 1,
                  transform: `scale(${zoomLevel}) translate(${panOffset.x / zoomLevel}px, ${panOffset.y / zoomLevel}px)`,
                  transformOrigin: 'center center',
                }}
                onError={() => setPlaybackError('The browser could not decode this video. Re-import it to prepare a compatible playback file.')}
                onLoadedMetadata={() => {
                  if (!videoRef.current.videoWidth || !videoRef.current.videoHeight) {
                    setPlaybackError('Audio loaded, but the browser could not decode video frames. Re-import this video to prepare a compatible playback file.');
                    setVideoReady(false);
                    return;
                  }
                  setPlaybackError('');
                  setVideoReady(true);
                  captureTotalFrameCount();
                  updateContainerSize();
                  setVideoDimensions({
                    width: videoRef.current.videoWidth,
                    height: videoRef.current.videoHeight,
                  });
                }}
                onPlay={() => setIsPlaying(true)}
                onPause={() => setIsPlaying(false)}
                onEnded={() => setIsPlaying(false)}
              />
              <VideoDrawer
                videoRef={videoRef}
                boundingBoxes={boundingBoxes}
                showPSHandBox={showPSHandBox}
                fps={fps}
                persons={persons}
                tasks={tasks}
                selectedTask={selectedTask}
                isPlaying={isPlaying}
                screen={screen}
                videoWidth={videoDimensions.width}
                videoHeight={videoDimensions.height}
                displayWidth={containerSize.width}
                displayHeight={containerSize.height}
                zoomLevel={zoomLevel}
                style={{
                  position: 'absolute',
                  top: 0,
                  left: 0,
                  width: '100%',
                  height: '100%',
                  objectFit: 'contain',
                  transform: `scale(${zoomLevel}) translate(${panOffset.x / zoomLevel}px, ${panOffset.y / zoomLevel}px)`,
                  transformOrigin: 'center center',
                  background: 'transparent',
                }}
                
              />
              {(boundingBoxes || showPSHandBox) && (
                <InteractiveOverlays
                  tasks={tasks}
                  editTaskBoundingBox={editTaskBoundingBox}
                  showPSHandBox={showPSHandBox}
                  onPSAngleEdit={editPSAngle}
                  persons={persons}
                  setTasks={setTasks}
                  fileName={fileName}
                  currentFrame={currentFrame}
                  zoomLevel={zoomLevel}
                  panOffset={panOffset}
                  screen={screen}
                  videoWidth={videoDimensions.width}
                  videoHeight={videoDimensions.height}
                  selectedTask={selectedTask}
                  fps={fps}
                  videoRef={videoRef}
                  isPlaying={isPlaying}
                  displayWidth={containerSize.width}
                  displayHeight={containerSize.height}
                />
              )}
            </div>

            <div className="flex flex-col items-center justify-center w-[10vw]">
              <Slider
                orientation="vertical"
                min={1}
                max={10}
                step={0.1}
                value={zoomLevel}
                onChange={handleZoomChange}
                aria-labelledby="Zoom"
                style={{ height: 300, width: 5}}
                valueLabelDisplay="auto"
                valueLabelFormat={(value) => `${value}x`}
              />
              <span className="text-md font-semibold text-gray-100 mt-4">Zoom</span>
            </div>
          </div>

          <div className="flex items-center pb-4 justify-center">
            <VideoControls videoRef={videoRef} fps={fps} isPlaying={isPlaying}/>
            {screen === 'taskDetails' && /^Hand Pronation (Left|Right)$/.test(tasks?.[selectedTask]?.name || '') && tasks?.[selectedTask]?.data?.landMarks && (() => {
              const task=tasks[selectedTask], rate=task.data.landmark_fps || fps;
              const frame=Math.round(currentFrame * rate / fps);
              const first=task.data.landmark_start_frame ?? Math.round(task.start*rate);
              const valid=!isPlaying && frame>=first && frame<first+task.data.landMarks.length;
              const edits=task.data.manual_ps_branch_edits || [];
              const button='ml-2 rounded bg-blue-600 px-2 py-1 text-sm text-white disabled:opacity-40';
              return <div className="ml-4 flex items-center gap-1" title="Adjust the angle from the current frame through the end of the task. Pause the video to edit.">
                <span className="text-sm text-gray-100">From frame {frame}:</span>
                <button type="button" className={button} disabled={!valid} onClick={()=>editPSAngle({branchEdit:{frame,offset:180}})}>+180°</button>
                <button type="button" className={button} disabled={!valid} onClick={()=>editPSAngle({branchEdit:{frame,offset:-180}})}>−180°</button>
                <button type="button" className={button} disabled={isPlaying || !edits.length} onClick={()=>editPSAngle({undoBranch:true})}>Undo last ({edits.length})</button>
              </div>;
            })()}
          </div>
        </div>
      )}
    </div>
  );
};

export default VideoPlayer;
