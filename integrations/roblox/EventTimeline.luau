--!strict
-- EventTimeline.luau
-- Original Character-Pixel animation timeline & threshold event dispatcher.
--
-- Fixes POC-03's exact-equality `f == 3` miss bug at 2x speed (and under large dt)
-- by checking threshold crossings:
--     prevFrame < event.frame and currFrame >= event.frame
-- Every event fires EXACTLY ONCE per clip instance/sequence (or per loop iteration
-- on looping clips).
--
-- Handles:
--   - frame skipping and large dt overshoot past the entire clip
--   - pause / resume without losing state or double-firing
--   - duplicate / stale sequenceId rejection
--   - arbitrary playback speed (0.25x, 1x, 2x, 4x, ...)
--   - defeat final-frame clamp (`hold = true`)

export type TimelineEvent = {
	name: string,
	frame: number, -- 0-based frame index
}

export type ClipDefinition = {
	fps: number,
	loop: boolean,
	hold: boolean?,
	frameCount: number,
	events: { TimelineEvent }?,
}

export type FiredEventRecord = {
	name: string,
	frame: number,
	sequenceId: number,
	stateName: string,
	loopIteration: number,
}

export type StepResult = {
	frameIndex: number, -- 0-based frame index
	completed: boolean,
	holding: boolean,
	paused: boolean,
	sequenceId: number,
	stateName: string?,
	firedEvents: { FiredEventRecord },
}

export type EventCallback = (record: FiredEventRecord) -> ()

export type EventTimeline = {
	stateName: string?,
	clip: ClipDefinition?,
	sequenceId: number,
	highestAcceptedSequence: number,
	speed: number,
	elapsed: number,
	frameIndex: number,
	prevFrameIndex: number,
	loopIteration: number,
	paused: boolean,
	completed: boolean,
	holding: boolean,
	_firedKeys: { [string]: boolean },
	_sortedEvents: { TimelineEvent },
	_onEvent: EventCallback?,
	play: (
		self: EventTimeline,
		stateName: string,
		clip: ClipDefinition,
		sequenceId: number,
		speed: number?
	) -> boolean,
	pause: (self: EventTimeline) -> (),
	resume: (self: EventTimeline) -> (),
	setSpeed: (self: EventTimeline, speed: number) -> (),
	step: (self: EventTimeline, dt: number) -> StepResult,
}

local EventTimeline = {}
EventTimeline.__index = EventTimeline

local function copyAndSortEvents(events: { TimelineEvent }?): { TimelineEvent }
	local out: { TimelineEvent } = {}
	if not events then
		return out
	end
	for _, ev in ipairs(events) do
		table.insert(out, {
			name = ev.name,
			frame = ev.frame,
		})
	end
	table.sort(out, function(a, b)
		if a.frame == b.frame then
			return a.name < b.name
		end
		return a.frame < b.frame
	end)
	return out
end

local function makeFiredKey(sequenceId: number, loopIteration: number, eventIdx: number): string
	return string.format("%d:%d:%d", sequenceId, loopIteration, eventIdx)
end

function EventTimeline.new(onEvent: EventCallback?): EventTimeline
	local self = setmetatable({
		stateName = nil,
		clip = nil,
		sequenceId = 0,
		highestAcceptedSequence = 0,
		speed = 1,
		elapsed = 0,
		frameIndex = 0,
		prevFrameIndex = -1,
		loopIteration = 0,
		paused = false,
		completed = false,
		holding = false,
		_firedKeys = {},
		_sortedEvents = {},
		_onEvent = onEvent,
	}, EventTimeline)

	return (self :: any) :: EventTimeline
end

function EventTimeline:_fireCrossedEvents(
	prevFrame: number,
	currFrame: number,
	outRecords: { FiredEventRecord }
)
	local clip = self.clip
	if not clip or not self.stateName then
		return
	end

	local lastFrame = math.max(0, clip.frameCount - 1)
	local clampedCurr = math.min(currFrame, lastFrame)

	for eventIdx, ev in ipairs(self._sortedEvents) do
		if ev.frame >= 0 and ev.frame <= lastFrame then
			if prevFrame < ev.frame and clampedCurr >= ev.frame then
				local key = makeFiredKey(self.sequenceId, self.loopIteration, eventIdx)
				if not self._firedKeys[key] then
					self._firedKeys[key] = true
					local record: FiredEventRecord = {
						name = ev.name,
						frame = ev.frame,
						sequenceId = self.sequenceId,
						stateName = self.stateName,
						loopIteration = self.loopIteration,
					}
					table.insert(outRecords, record)
					if self._onEvent then
						self._onEvent(record)
					end
				end
			end
		end
	end
end

-- Starts a new clip sequence. Rejects duplicate or stale sequenceIds.
function EventTimeline:play(
	stateName: string,
	clip: ClipDefinition,
	sequenceId: number,
	speed: number?
): boolean
	if sequenceId <= self.highestAcceptedSequence then
		-- Reject duplicate or out-of-order stale sequence ID.
		return false
	end

	assert(clip.frameCount >= 1, "Clip frameCount must be >= 1")
	assert(clip.fps > 0, "Clip fps must be > 0")

	self.highestAcceptedSequence = sequenceId
	self.sequenceId = sequenceId
	self.stateName = stateName
	self.clip = clip
	self.speed = if speed ~= nil then math.max(0, speed) else 1
	self.elapsed = 0
	self.frameIndex = 0
	self.prevFrameIndex = -1
	self.loopIteration = 0
	self.paused = false
	self.completed = false
	self.holding = false
	self._firedKeys = {}
	self._sortedEvents = copyAndSortEvents(clip.events)

	-- Fire any frame-0 events immediately on clip start without double-firing later.
	local initialEvents: { FiredEventRecord } = {}
	self:_fireCrossedEvents(-1, 0, initialEvents)
	self.prevFrameIndex = 0

	return true
end

function EventTimeline:pause()
	self.paused = true
end

function EventTimeline:resume()
	self.paused = false
end

function EventTimeline:setSpeed(speed: number)
	self.speed = math.max(0, speed)
end

function EventTimeline:step(dt: number): StepResult
	local firedEvents: { FiredEventRecord } = {}
	local clip = self.clip

	if not clip or not self.stateName then
		return {
			frameIndex = 0,
			completed = true,
			holding = false,
			paused = self.paused,
			sequenceId = self.sequenceId,
			stateName = nil,
			firedEvents = firedEvents,
		}
	end

	if self.paused or self.completed or self.holding or dt <= 0 or self.speed <= 0 then
		return {
			frameIndex = self.frameIndex,
			completed = self.completed,
			holding = self.holding,
			paused = self.paused,
			sequenceId = self.sequenceId,
			stateName = self.stateName,
			firedEvents = firedEvents,
		}
	end

	local lastFrame = clip.frameCount - 1
	local frameDuration = 1 / clip.fps
	local clipDuration = clip.frameCount * frameDuration
	local scaledDt = dt * self.speed

	if clip.loop then
		local totalElapsed = self.elapsed + scaledDt
		local remaining = totalElapsed
		local currIter = self.loopIteration
		local prevFrame = self.prevFrameIndex

		-- Step across loop boundaries accurately so no iteration misses events.
		local maxSafetyIters = 100
		local safetyCount = 0
		while remaining >= clipDuration and safetyCount < maxSafetyIters do
			safetyCount += 1
			self:_fireCrossedEvents(prevFrame, lastFrame, firedEvents)
			remaining -= clipDuration
			currIter += 1
			self.loopIteration = currIter
			prevFrame = -1
		end

		local wrappedElapsed = remaining % clipDuration
		local currFrame = math.min(lastFrame, math.floor(wrappedElapsed / frameDuration))
		self:_fireCrossedEvents(prevFrame, currFrame, firedEvents)

		self.elapsed = wrappedElapsed
		self.frameIndex = currFrame
		self.prevFrameIndex = currFrame
	else
		local nextElapsed = self.elapsed + scaledDt
		local rawFrame = math.floor(nextElapsed / frameDuration)
		local reachedEnd = rawFrame >= lastFrame or nextElapsed >= clipDuration
		local currFrame = math.min(lastFrame, rawFrame)

		-- Even on huge dt overshoot past entire clip, evaluate crossings up to lastFrame.
		self:_fireCrossedEvents(self.prevFrameIndex, currFrame, firedEvents)

		self.elapsed = math.min(nextElapsed, clipDuration)
		self.frameIndex = currFrame
		self.prevFrameIndex = currFrame

		if reachedEnd then
			if clip.hold then
				-- Clamp permanently on final frame (e.g. defeat).
				self.frameIndex = lastFrame
				self.holding = true
				self.completed = true
			else
				self.completed = true
			end
		end
	end

	return {
		frameIndex = self.frameIndex,
		completed = self.completed,
		holding = self.holding,
		paused = self.paused,
		sequenceId = self.sequenceId,
		stateName = self.stateName,
		firedEvents = firedEvents,
	}
end

return EventTimeline
