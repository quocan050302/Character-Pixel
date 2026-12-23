--!strict
-- PreviewHarness.client.luau
-- Original standalone Roblox Studio preview harness for Character-Pixel exports.
--
-- Features:
--   - Unified normalized pivot anchor [96/192, 184/192] across 1x & 2x scales
--   - Common horizontal ground baseline so both scales remain foot-planted
--   - Explicit [MOCK] labels on all preview combat events
--   - Structured event trace log proving:
--       1) attack 1x fires hit cue exactly once
--       2) attack 2x fires hit cue exactly once (POC-03 bug regression check)
--       3) large dt overshoot past entire clip still fires hit cue
--       4) defeat holds final frame (clamp)
--       5) duplicate/stale sequenceId is rejected
--
-- Usage:
--   Place AtlasAdapter.luau, EventTimeline.luau, and exported RectsPreview.luau
--   as sibling ModuleScripts in ReplicatedStorage.CharacterPixelPreview,
--   configure PAGE_ASSETS with rbxasset:// (local staged) or rbxassetid:// URIs,
--   then run Play in Roblox Studio.

local Players = game:GetService("Players")
local ReplicatedStorage = game:GetService("ReplicatedStorage")
local RunService = game:GetService("RunService")

local previewFolder = ReplicatedStorage:WaitForChild("CharacterPixelPreview")
local AtlasAdapter = require(previewFolder:WaitForChild("AtlasAdapter"))
local EventTimeline = require(previewFolder:WaitForChild("EventTimeline"))
local RectsPreview = require(previewFolder:WaitForChild("RectsPreview"))

-- Map 0-based page keys ("0", "1", "2") to local staged rbxasset:// or cloud rbxassetid:// URIs.
local PAGE_ASSETS: { [string]: string } = {
	["0"] = string.format("rbxasset://character_pixel/%s/%s.png", RectsPreview.Id, RectsPreview.Id),
	["1"] = string.format("rbxasset://character_pixel/%s/%s_1.png", RectsPreview.Id, RectsPreview.Id),
	["2"] = string.format("rbxasset://character_pixel/%s/%s_2.png", RectsPreview.Id, RectsPreview.Id),
}

-- Unified normalized foot pivot (canonical: [96/192, 184/192]).
local NORM_PIVOT_X = if RectsPreview.NormalizedPivot then RectsPreview.NormalizedPivot[1] else (96 / 192)
local NORM_PIVOT_Y = if RectsPreview.NormalizedPivot then RectsPreview.NormalizedPivot[2] else (184 / 192)
local CELL_W = RectsPreview.Cell[1]
local CELL_H = RectsPreview.Cell[2]

local GROUND_BASELINE_Y = 0.78

local function createSpriteSlot(parent: Instance, name: string, scale: number, xOffsetScale: number): ImageLabel
	local img = Instance.new("ImageLabel")
	img.Name = name
	img.BackgroundTransparency = 1
	img.BorderSizePixel = 0
	img.AnchorPoint = Vector2.new(NORM_PIVOT_X, NORM_PIVOT_Y)
	img.Position = UDim2.new(xOffsetScale, 0, GROUND_BASELINE_Y, 0)
	img.Size = UDim2.fromOffset(CELL_W * scale, CELL_H * scale)
	img.ResampleMode = Enum.ResamplerMode.Pixelated
	img.Parent = parent

	local label = Instance.new("TextLabel")
	label.Name = "Label"
	label.BackgroundTransparency = 1
	label.Size = UDim2.new(1, 0, 0, 20)
	label.Position = UDim2.new(0, 0, 1, 6)
	label.TextColor3 = Color3.fromRGB(220, 232, 255)
	label.TextSize = 14
	label.Font = Enum.Font.Code
	label.Text = string.format("%s (%dx) [MOCK]", RectsPreview.Id, scale)
	label.Parent = img

	return img
end

local function makeClipDef(stateData: any)
	return {
		fps = stateData.fps,
		loop = stateData.loop,
		hold = stateData.hold,
		frameCount = #stateData.frames,
		events = stateData.events,
	}
end

local function buildGui()
	local player = Players.LocalPlayer
	local playerGui = player:WaitForChild("PlayerGui")

	local screenGui = Instance.new("ScreenGui")
	screenGui.Name = "CharacterPixelPreviewGui"
	screenGui.ResetOnSpawn = false
	screenGui.IgnoreGuiInset = true
	screenGui.Parent = playerGui

	local bg = Instance.new("Frame")
	bg.Name = "Stage"
	bg.Size = UDim2.fromScale(1, 1)
	bg.BackgroundColor3 = Color3.fromRGB(6, 4, 24)
	bg.BorderSizePixel = 0
	bg.Parent = screenGui

	-- Common ground baseline across both 1x and 2x scales.
	local baseline = Instance.new("Frame")
	baseline.Name = "GroundBaseline"
	baseline.AnchorPoint = Vector2.new(0.5, 0.5)
	baseline.Position = UDim2.new(0.5, 0, GROUND_BASELINE_Y, 0)
	baseline.Size = UDim2.new(0.9, 0, 0, 2)
	baseline.BackgroundColor3 = Color3.fromRGB(0, 212, 255)
	baseline.BorderSizePixel = 0
	baseline.Parent = bg

	local sprite1x = createSpriteSlot(bg, "Sprite1x", 1, 0.34)
	local sprite2x = createSpriteSlot(bg, "Sprite2x", 2, 0.64)

	local traceLabel = Instance.new("TextLabel")
	traceLabel.Name = "TraceLog"
	traceLabel.BackgroundColor3 = Color3.fromRGB(14, 18, 38)
	traceLabel.BackgroundTransparency = 0.2
	traceLabel.BorderSizePixel = 0
	traceLabel.AnchorPoint = Vector2.new(0.5, 0)
	traceLabel.Position = UDim2.new(0.5, 0, 0.04, 0)
	traceLabel.Size = UDim2.new(0.9, 0, 0, 110)
	traceLabel.TextXAlignment = Enum.TextXAlignment.Left
	traceLabel.TextYAlignment = Enum.TextYAlignment.Top
	traceLabel.TextColor3 = Color3.fromRGB(255, 224, 128)
	traceLabel.TextSize = 13
	traceLabel.Font = Enum.Font.Code
	traceLabel.Text = "[MOCK] Initializing preview harness..."
	traceLabel.Parent = bg

	return sprite1x, sprite2x, traceLabel
end

local function runDeterministicSelfChecks(traceLines: { string })
	local function pushTrace(msg: string)
		print(msg)
		table.insert(traceLines, msg)
	end

	local attackState = RectsPreview.States.attack
	local defeatState = RectsPreview.States.defeat

	-- 1) attack 2x speed regression test (POC-03 missed frame 3 at 2x speed)
	local hitCount2x = 0
	local tl2x = EventTimeline.new(function(rec)
		hitCount2x += 1
		pushTrace(
			string.format(
				"[MOCK] attack2x event=%s frame=%d seq=%d (threshold crossed)",
				rec.name,
				rec.frame,
				rec.sequenceId
			)
		)
	end)
	tl2x:play("attack", makeClipDef(attackState), 1, 2)
	for _ = 1, 10 do
		tl2x:step(1 / 12) -- steps 2 frames per tick at 2x speed
	end
	assert(hitCount2x == 1, string.format("[MOCK] FAIL: attack2x hitCount=%d (expected 1)", hitCount2x))

	-- 2) large dt overshoot past entire clip
	local hitCountOvershoot = 0
	local tlOver = EventTimeline.new(function(rec)
		hitCountOvershoot += 1
		pushTrace(string.format("[MOCK] overshoot event=%s frame=%d seq=%d", rec.name, rec.frame, rec.sequenceId))
	end)
	tlOver:play("attack", makeClipDef(attackState), 2, 1)
	local overResult = tlOver:step(10.0)
	assert(hitCountOvershoot == 1, "[MOCK] FAIL: large dt overshoot must fire hit once")
	assert(overResult.completed, "[MOCK] FAIL: large dt overshoot must complete clip")

	-- 3) stale/duplicate sequence rejection
	local rejected = tlOver:play("attack", makeClipDef(attackState), 2, 1)
	assert(not rejected, "[MOCK] FAIL: duplicate sequenceId must be rejected")

	-- 4) defeat final-frame clamp
	local tlDefeat = EventTimeline.new()
	tlDefeat:play("defeat", makeClipDef(defeatState), 3, 1)
	local defeatResult = tlDefeat:step(5.0)
	local expectedLast = #defeatState.frames - 1
	assert(
		defeatResult.holding and defeatResult.frameIndex == expectedLast,
		string.format("[MOCK] FAIL: defeat must clamp to frame %d", expectedLast)
	)

	pushTrace(
		string.format(
			"[MOCK] PASS: attack2x=1, overshoot=1, duplicateRejected=true, defeatClamp=%d",
			expectedLast
		)
	)
end

local function main()
	local sprite1x, sprite2x, traceLabel = buildGui()
	local adapter1x = AtlasAdapter.new(sprite1x, PAGE_ASSETS)
	local adapter2x = AtlasAdapter.new(sprite2x, PAGE_ASSETS)
	adapter1x:setPivotAnchor(NORM_PIVOT_X, NORM_PIVOT_Y)
	adapter2x:setPivotAnchor(NORM_PIVOT_X, NORM_PIVOT_Y)
	adapter1x:preload()

	local traceLines: { string } = {}
	runDeterministicSelfChecks(traceLines)
	traceLabel.Text = table.concat(traceLines, "\n")

	-- Live side-by-side playback loop: 1x on left, 2x on right.
	local seq = 10
	local tl1 = EventTimeline.new(function(rec)
		print(string.format("[MOCK] LIVE 1x %s.%s @ frame %d (seq %d)", rec.stateName, rec.name, rec.frame, rec.sequenceId))
	end)
	local tl2 = EventTimeline.new(function(rec)
		print(string.format("[MOCK] LIVE 2x %s.%s @ frame %d (seq %d)", rec.stateName, rec.name, rec.frame, rec.sequenceId))
	end)

	local attackState = RectsPreview.States.attack
	seq += 1
	tl1:play("attack", makeClipDef(attackState), seq, 1)
	tl2:play("attack", makeClipDef(attackState), seq, 2)

	RunService.RenderStepped:Connect(function(dt)
		local r1 = tl1:step(dt)
		local r2 = tl2:step(dt)

		adapter1x:applyFrame(attackState.frames[r1.frameIndex + 1])
		adapter2x:applyFrame(attackState.frames[r2.frameIndex + 1])

		if r1.completed and r2.completed then
			seq += 1
			tl1:play("attack", makeClipDef(attackState), seq, 1)
			tl2:play("attack", makeClipDef(attackState), seq, 2)
		end
	end)
end

main()
