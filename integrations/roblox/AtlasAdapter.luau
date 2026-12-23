--!strict
-- AtlasAdapter.luau
-- Original Character-Pixel runtime adapter for multi-page Roblox pixel sprite atlases.
-- Applies { x, y, w, h, pageKey } rects with Enum.ResamplerMode.Pixelated,
-- handles page switching, missing-page fallback, and ContentProvider preloading.

local ContentProvider = game:GetService("ContentProvider")

export type FrameRect = {
	x: number,
	y: number,
	w: number,
	h: number,
	pageKey: string,
}

export type AtlasAdapterOptions = {
	fallbackPageKey: string?,
	warnOnce: boolean?,
	onMissingPage: ((pageKey: string) -> ())?,
}

export type AtlasAdapter = {
	image: ImageLabel | ImageButton,
	pageAssets: { [string]: string },
	currentPageKey: string?,
	fallbackPageKey: string?,
	warnOnce: boolean,
	onMissingPage: ((pageKey: string) -> ())?,
	_warnedKeys: { [string]: boolean },
	applyFrame: (self: AtlasAdapter, rect: FrameRect) -> boolean,
	setPivotAnchor: (self: AtlasAdapter, normalizedPivotX: number, normalizedPivotY: number) -> (),
	setPageAssets: (self: AtlasAdapter, pageAssets: { [string]: string }) -> (),
	preload: (self: AtlasAdapter, onProgress: ((assetId: string, status: Enum.AssetFetchStatus) -> ())?) -> boolean,
}

local AtlasAdapter = {}
AtlasAdapter.__index = AtlasAdapter

function AtlasAdapter.new(
	imageObject: ImageLabel | ImageButton,
	pageAssets: { [string]: string },
	options: AtlasAdapterOptions?
): AtlasAdapter
	assert(
		imageObject ~= nil and (imageObject:IsA("ImageLabel") or imageObject:IsA("ImageButton")),
		"AtlasAdapter requires an ImageLabel or ImageButton"
	)

	-- Enforce crisp nearest-neighbor pixel rendering at all times.
	imageObject.ResampleMode = Enum.ResamplerMode.Pixelated

	local opts: AtlasAdapterOptions = options or {}
	local self = setmetatable({
		image = imageObject,
		pageAssets = table.clone(pageAssets),
		currentPageKey = nil,
		fallbackPageKey = opts.fallbackPageKey,
		warnOnce = if opts.warnOnce ~= nil then opts.warnOnce else true,
		onMissingPage = opts.onMissingPage,
		_warnedKeys = {},
	}, AtlasAdapter)

	return (self :: any) :: AtlasAdapter
end

function AtlasAdapter:setPivotAnchor(normalizedPivotX: number, normalizedPivotY: number)
	self.image.AnchorPoint = Vector2.new(normalizedPivotX, normalizedPivotY)
end

function AtlasAdapter:setPageAssets(pageAssets: { [string]: string })
	self.pageAssets = table.clone(pageAssets)
	self.currentPageKey = nil
	self._warnedKeys = {}
end

function AtlasAdapter:_resolveAsset(pageKey: string): (string?, string?)
	local direct = self.pageAssets[pageKey]
	if direct and direct ~= "" then
		return direct, pageKey
	end

	-- Report missing page key (once per key by default).
	if not self.warnOnce or not self._warnedKeys[pageKey] then
		self._warnedKeys[pageKey] = true
		warn(string.format("[AtlasAdapter] Missing atlas page key '%s'", tostring(pageKey)))
		if self.onMissingPage then
			self.onMissingPage(pageKey)
		end
	end

	if self.fallbackPageKey then
		local fallbackAsset = self.pageAssets[self.fallbackPageKey]
		if fallbackAsset and fallbackAsset ~= "" then
			return fallbackAsset, self.fallbackPageKey
		end
	end

	return nil, nil
end

function AtlasAdapter:applyFrame(rect: FrameRect): boolean
	local pageKey = tostring(rect.pageKey)
	local assetUri, resolvedKey = self:_resolveAsset(pageKey)

	-- Keep pixelated resampling locked even if external code modifies the object.
	if self.image.ResampleMode ~= Enum.ResamplerMode.Pixelated then
		self.image.ResampleMode = Enum.ResamplerMode.Pixelated
	end

	if not assetUri then
		self.image.Image = ""
		self.currentPageKey = nil
		return false
	end

	if self.currentPageKey ~= resolvedKey or self.image.Image ~= assetUri then
		self.image.Image = assetUri
		self.currentPageKey = resolvedKey
	end

	self.image.ImageRectOffset = Vector2.new(rect.x, rect.y)
	self.image.ImageRectSize = Vector2.new(rect.w, rect.h)
	return resolvedKey == pageKey
end

function AtlasAdapter:preload(onProgress: ((assetId: string, status: Enum.AssetFetchStatus) -> ())?): boolean
	local assets: { string } = {}
	for _, uri in pairs(self.pageAssets) do
		if type(uri) == "string" and uri ~= "" then
			table.insert(assets, uri)
		end
	end

	if #assets == 0 then
		return true
	end

	table.sort(assets)
	local ok, err = pcall(function()
		ContentProvider:PreloadAsync(assets, onProgress)
	end)
	if not ok then
		warn(string.format("[AtlasAdapter] PreloadAsync failed: %s", tostring(err)))
		return false
	end
	return true
end

return AtlasAdapter
