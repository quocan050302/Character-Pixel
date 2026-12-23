--!strict
-- MockCombatServer.server.luau
-- Original [MOCK] server-authoritative combat event emitter for Character-Pixel preview.
--
-- Security boundary demonstrated:
--   - All damage and hit confirmation are calculated strictly on the server.
--   - Client animation frames are NEVER trusted to report damage or hits.
--   - Every mock event and log line is explicitly tagged with [MOCK].

local ReplicatedStorage = game:GetService("ReplicatedStorage")

local REMOTE_FOLDER_NAME = "CharacterPixelMockCombat"
local MIN_ACTION_INTERVAL_SEC = 0.25

type MockActorState = {
	actorId: string,
	hp: number,
	maxHp: number,
	attackPower: number,
	lastSequenceId: number,
	lastActionTime: number,
}

local function getOrCreateFolder(): Folder
	local existing = ReplicatedStorage:FindFirstChild(REMOTE_FOLDER_NAME)
	if existing and existing:IsA("Folder") then
		return existing
	end
	local folder = Instance.new("Folder")
	folder.Name = REMOTE_FOLDER_NAME
	folder.Parent = ReplicatedStorage
	return folder
end

local function getOrCreateRemoteEvent(parent: Instance, name: string): RemoteEvent
	local existing = parent:FindFirstChild(name)
	if existing and existing:IsA("RemoteEvent") then
		return existing
	end
	local ev = Instance.new("RemoteEvent")
	ev.Name = name
	ev.Parent = parent
	return ev
end

local folder = getOrCreateFolder()
local requestAttackRemote = getOrCreateRemoteEvent(folder, "MockRequestAttack")
local combatEventRemote = getOrCreateRemoteEvent(folder, "MockCombatEvent")

-- Server-owned [MOCK] state (never populated from client payloads).
local playerActors: { [number]: MockActorState } = {}
local mockDummyHp = 500

local function getActorState(player: Player): MockActorState
	local existing = playerActors[player.UserId]
	if existing then
		return existing
	end
	local created: MockActorState = {
		actorId = "gate_warden",
		hp = 1000,
		maxHp = 1000,
		attackPower = 42,
		lastSequenceId = 0,
		lastActionTime = 0,
	}
	playerActors[player.UserId] = created
	return created
end

requestAttackRemote.OnServerEvent:Connect(function(player: Player, clientSequenceId: any)
	-- Validate sequenceId type and monotonic order (never accept damage from client).
	if type(clientSequenceId) ~= "number" or clientSequenceId ~= math.floor(clientSequenceId) then
		warn(string.format("[MOCK][SERVER] Invalid sequenceId from %s", player.Name))
		return
	end

	local actor = getActorState(player)
	local now = os.clock()

	if clientSequenceId <= actor.lastSequenceId then
		warn(string.format("[MOCK][SERVER] Rejected stale/duplicate seq=%d from %s", clientSequenceId, player.Name))
		return
	end

	if (now - actor.lastActionTime) < MIN_ACTION_INTERVAL_SEC then
		warn(string.format("[MOCK][SERVER] Rate-limited seq=%d from %s", clientSequenceId, player.Name))
		return
	end

	actor.lastSequenceId = clientSequenceId
	actor.lastActionTime = now

	-- Server computes damage solely from server-owned stats.
	local serverDamage = actor.attackPower
	mockDummyHp = math.max(0, mockDummyHp - serverDamage)

	local payload = {
		tag = "[MOCK]",
		authoritative = true,
		eventType = "attack_confirmed",
		actorId = actor.actorId,
		sequenceId = clientSequenceId,
		damageDealt = serverDamage,
		targetHpRemaining = mockDummyHp,
	}

	print(
		string.format(
			"[MOCK][SERVER] Confirmed attack seq=%d player=%s damage=%d dummyHp=%d",
			clientSequenceId,
			player.Name,
			serverDamage,
			mockDummyHp
		)
	)
	combatEventRemote:FireAllClients(payload)

	if mockDummyHp == 0 then
		-- Reset mock target dummy for continuous local preview.
		mockDummyHp = 500
		combatEventRemote:FireAllClients({
			tag = "[MOCK]",
			authoritative = true,
			eventType = "target_reset",
			targetHpRemaining = mockDummyHp,
		})
	end
end)

game:GetService("Players").PlayerRemoving:Connect(function(player: Player)
	playerActors[player.UserId] = nil
end)
