#pragma once

#include "core/types.hpp"
#include "core/catalog_manager.hpp"
#include "platform/platform_interface.hpp"
#include "ui/theme.hpp"
#include "ui/i18n.hpp"
#include "ui/video_player.hpp"
#include <memory>
#include <vector>
#include <string>
#include <map>
#include <set>
#include <thread>
#include <mutex>
#include <atomic>

struct SDL_Window;
struct SDL_Renderer;
struct SDL_Texture;
typedef struct _TTF_Font TTF_Font;

namespace h3h {
namespace ui {

enum class Tab {
    Home = 0,
    Catalog = 1,
    VideoIcons = 2,
    MyGames = 3,
    Downloads = 4,
    Settings = 5
};

enum class CatalogViewMode {
    Categories = 0,
    GameGrid = 1
};

enum class CatalogSortMode {
    Default = 0,
    InstalledOnly = 1,
    IconsOnly = 2,
    AudioOnly = 3,
    HevcOnly = 4,
    FavoritesOnly = 5,
    Alphabetical = 6,
    VariantsCount = 7
};

enum class ActionSheetCmd {
    InstallCombo = 0,
    AppendNewSlot = 1,
    FullscreenPreview = 2,
    CycleActiveSlot = 3,
    DeleteExtraSlots = 4,
    LinkForwarderToCatalog = 5,
    AssignToAnotherGame = 6,
    ToggleFavorite = 7,
    OpenLocalRecordings = 8,
    DeleteInstalled = 9,
    InstallNewGamesPack = 10
};

struct ActionSheetItem {
    ActionSheetCmd cmd;
    std::string label;
    std::string badge;
    Color accent{0x00, 0xF0, 0xFF, 0xFF};
};

struct StorageStats {
    uint64_t totalSdBytes{0};
    uint64_t freeSdBytes{0};
    int coversCount{0};
    uint64_t coversBytes{0};
    int iconsCount{0};
    uint64_t iconsBytes{0};
    int thumbsCount{0};
    uint64_t thumbsBytes{0};
    int vidCacheCount{0};
    uint64_t vidCacheBytes{0};
};

enum class MyGamesPane {
    GamesList,
    VariantsList
};

enum class DialogType {
    None,
    ConfirmInstall,
    ConfirmInstallAll,
    ConfirmRestore,
    ConfirmDelete,
    ConfirmInstallLocalRecording,
    ConfirmDeleteCorrupted,
    IntegrityCheckResult,
    MessageAlert,
    UpdateAvailable,
    UpdateProgress,
    UpdateSuccess
};

class App {
public:
    App(std::unique_ptr<IPlatform> platform);
    ~App();

    bool init();
    void run();
    void shutdown();
    void setRunningNroPath(const std::string& path) { m_runningNroPath = path; }

    // Event handling & Frame update
    void handleInput();
    void update();
    void onButtonPress(int button);
    void handleTouchTap(int mx, int my);
    void handleTouchDrag(int startX, int startY, int deltaY);
    void handleTouchSwipe(int startX, int startY, int endX, int endY);

    // Business Logic
    void refreshInstalledGames();
    void fetchRemoteCatalog();
    void installAllMissing();
    int getMissingCoversCount() const;

    void queueDownload(const InstalledTitle& title, const Variant& variant);
    void queueDownloadIconOnly(const InstalledTitle& title, const Variant& variant);
    void queueDownloadCoverOnly(const InstalledTitle& title, const Variant& variant);
    void queueDownloadAppendSlot(const InstalledTitle& title, const Variant& variant);
    void queueComboPack(const InstalledTitle& targetGame, const GameCatalogEntry& sourceEntry, int preferredCoverIdx = 0);

    // Unified Controls, Action Sheet, Alpha Jump & Ideas 1-6
    void switchGlobalTab(int delta);
    void jumpAlphabetical(int dir);
    void openActionSheetForCurrentContext();
    void closeActionSheet();
    void executeActionSheetSelection();
    void renderActionSheet();
    void rebuildMyGamesFilter();
    void openMyGamesKeyboard();
    void startForwarderLinkSearch(const InstalledTitle& game);
    void cancelForwarderLinkMode();
    void executeActivateCoverSlot(const std::string& titleId, int slotIndex);
    void loadAppSettings();
    void saveAppSettings();
    void detectNewInstalledGamesOnBoot();
    void runAutoCoverRotationOnBoot();
    void installAllNewlyDetectedGames();

    void executeRestoreBackup(const std::string& titleId);
    void executeDeleteCover(const std::string& titleId);
    void executeCycleNextCover(const std::string& titleId);
    void executeDeleteCoverVariant(const std::string& titleId, int index);
    void executeDeleteAllCovers(const std::string& titleId);
    void executeDeleteIcon(const std::string& titleId);
    void updateApplicationNro();
    void checkForUpdates(bool manualTrigger);

    // Render Passes
    void render();
    void renderHeader();
    void renderFooter();
    void renderTabHome();
    void renderTabCatalog();
    void renderTabVideoIcons();
    void renderTabMyGames();
    void renderTabDownloads();
    void renderTabSettings();
    void renderCategoriesView();
    void renderDialog();
    void renderFullscreenPreview();

    void loadPreviewTexture(const std::string& titleId, const Variant& variant);
    void openFullscreenPreviewForGame(const InstalledTitle& g, int variantIndex);
    void openFullscreenPreviewForCatalogGame(const GameCatalogEntry& entry, int variantIndex);
    void openFullscreenVideoIconPreview(const GameCatalogEntry& entry, int variantIndex);
    void closeFullscreenPreview();

    // Feature 3: Local 4IFIR Recordings Browser
    void openRecordingsBrowser(const std::string& titleId, const std::string& gameName);
    void closeRecordingsBrowser();
    void renderRecordingsBrowser();
    void executeInstallLocalRecording();

    // Target Game Picker (Assign background to any installed game)
    void openGamePicker(const Variant& variant, const std::string& sourceGameName);
    void closeGamePicker();
    void renderGamePicker();

    // Collection / Variant Browser (Browse variants by name with static + live mini-previews)
    void openCollectionBrowser(const GameCatalogEntry& entry, const std::string& overrideTargetTid = "", const std::string& overrideTargetName = "");
    void closeCollectionBrowser();
    void renderCollectionBrowser();
    void loadCollectionThumbnail(const Variant& variant);

    // Catalog Filtering, Sorting, Search & Live Split-Studio Dock
    void rebuildCatalogFilter();
    void openCatalogKeyboard();
    void cycleCatalogSortMode();
    int getSelectedCatalogVariantIndex(const GameCatalogEntry& entry) const;
    void loadCatalogDockPreview(const GameCatalogEntry& entry, const Variant& coverVar);

    // Feature: Video Icons Section (Stage 5)
    void rebuildVideoIconsFilter();
    void openVideoIconsKeyboard();
    bool isIconInstalled(const std::string& titleId) const;
    const InstalledTitle* findInstalledGameForCatalogEntry(const std::string& catalogTitleId) const;
    int getSelectedVideoIconVariantIndex(const GameCatalogEntry& entry) const;
    void loadVideoIconDockPreview(const GameCatalogEntry& entry, const Variant& iconVar);

    // Cache Sanitization & Variant Extraction Helpers
    void sanitizeThumbCache();
    static std::vector<Variant> getUniqueIconVariants(const GameCatalogEntry& entry);
    static std::vector<Variant> getCoverVariants(const GameCatalogEntry& entry);
    SDL_Texture* getOrRequestRowThumb(const std::string& cacheKey, const std::string& thumbUrl, bool highPriority = false);
    SDL_Texture* findCachedThumbTexture(const std::string& titleId, const Variant& variant, bool isIcon);
    void clearRowThumbTextures();
    void updateRowThumbPrefetcher();
    void updateAsyncPreviewWorkers();
    void renderBootSplash(const std::string& statusText, double progressPct);
    const char* tr(const char* ru, const char* en) const {
        return (m_language == Language::English) ? en : ru;
    }

    // Feature 1: Favorites System
    void loadFavorites();
    void saveFavorites();
    bool isVariantFavorite(const std::string& titleId, const std::string& variantId) const;
    void toggleFavoriteVariant(const std::string& titleId, const Variant& variant);
    bool hasGameFavorites(const std::string& titleId) const;

    // Feature 6: Storage & Cache Manager
    void refreshStorageStats();
    void clearThumbnailCache();
    void clearVideoPreviewCache();
    const StorageStats& getStorageStats() const { return m_storageStats; }

    // Feature 7: Batch Multi-Select Checklist
    void toggleBatchSelection(const std::string& titleId);
    void clearBatchSelection();
    void installBatchSelected();
    bool isBatchSelected(const std::string& titleId) const { return m_batchSelectedTitleIds.count(titleId) > 0; }
    size_t getBatchSelectionCount() const { return m_batchSelectedTitleIds.size(); }

    // Feature 5: Integrity Scanner & Network Diagnostics (v1.6.0)
    void runIntegrityCheck();
    void executeDeleteCorruptedCovers();
    void runNetworkDiagnostics();

    // Drawing helpers (TorrentShopNX & 4IFIR Glass Theme)
    void drawRect(int x, int y, int w, int h, Color color);
    void drawRectOutline(int x, int y, int w, int h, Color color, int thickness = 2);
    void drawNeonGradientOutline(int x, int y, int w, int h, int thickness = 2);
    void drawRoundedRect(int x, int y, int w, int h, int radius, Color color);
    void drawRoundedOutline(int x, int y, int w, int h, int radius, Color topColor, Color bottomColor, int thickness = 2);
    void drawNeonRoundedOutline(int x, int y, int w, int h, int radius, int thickness = 2);
    void drawCircle(int cx, int cy, int r, Color col, bool fill = true);
    void drawLoadingSpinner(int cx, int cy, int r, Color col);
    void drawWifiIcon(int cx, int cy, Color col);
    void drawSearchIcon(int cx, int cy, Color col);
    void drawMiniIcon(int cx, int cy, const std::string& kind, Color col);
    void drawGlassCard(int x, int y, int w, int h, bool isFocused, bool isElevated = false);
    void drawCapsuleProgressBar(int x, int y, int w, int h, double percent);
    void drawButtonBadge(int x, int y, const std::string& key, const std::string& label, Color badgeCol = Theme::COLOR_TEXT_PRIMARY);
    void drawTileIconVector(int cx, int cy, int tileIdx, bool isFocused);
    void drawCategoryEmblem(int cx, int cy, const std::string& iconType, Color col);
    int measureTextWidth(const std::string& text, int sizePx = 16);
    void drawText(const std::string& text, int x, int y, Color color, int sizePx = 16, int maxWidth = 0);
    void drawTextCentered(const std::string& text, int cx, int y, Color color, int sizePx = 16, int maxWidth = 0);
    void drawTextRight(const std::string& text, int rightX, int y, Color color, int sizePx = 16, int maxWidth = 0);
    void drawBitmapTextFallback(const std::string& text, int x, int y, Color color);
    TTF_Font* getFont(int sizePx);

    void drawDashboardTile(int x, int y, int w, int h, int tileIdx, const std::string& title, const std::string& sub, bool isFocused);
    void drawSummaryCard(int x, int y, int w, int h, const std::string& header, const std::string& line1, const std::string& line2, const std::string& badgeText = "");
    void drawCategoryCard(int x, int y, int w, int h, const std::string& iconType, const std::string& title, const std::string& desc, const std::string& countText, bool isFocused, Color accentCol);
    void drawPillButton(int x, int y, int w, int h, const std::string& text, bool isFocused, Color textCol = Theme::COLOR_TEXT_PRIMARY);

    void loadTabIcons();
    void freeTabIcons();
    void clearTextCache();

private:
    std::unique_ptr<IPlatform> m_platform;
    CatalogManager m_catalogManager;

    // Window and Renderer
    SDL_Window* m_window{nullptr};
    SDL_Renderer* m_renderer{nullptr};
    std::map<int, TTF_Font*> m_fonts;
    const void* m_fontMemBuffer{nullptr};
    size_t m_fontMemSize{0};

    // TTF Font & Rendered Text Texture Cache (60 FPS optimization)
    struct TextCacheKey {
        std::string text;
        int sizePx{16};
        uint32_t colorRgba{0xFFFFFFFF};

        bool operator<(const TextCacheKey& o) const {
            if (sizePx != o.sizePx) return sizePx < o.sizePx;
            if (colorRgba != o.colorRgba) return colorRgba < o.colorRgba;
            return text < o.text;
        }
    };

    struct TextCacheEntry {
        SDL_Texture* texture{nullptr};
        int width{0};
        int height{0};
        uint32_t lastUsedFrame{0};
    };

    std::map<TextCacheKey, TextCacheEntry> m_textCache;
    std::map<std::string, int> m_textWidthCache;
    uint32_t m_renderFrameIndex{0};
    uint32_t m_lastStorageRefreshTick{0};

    // State
    bool m_running{true};
    Language m_language{Language::Russian};
    Tab m_activeTab{Tab::Home};

    std::vector<InstalledTitle> m_installedGames;
    std::vector<DownloadTask> m_downloadQueue;
    SystemInfo m_sysInfo;
    std::string m_runningNroPath;

    // Dynamic 60 FPS UI Animation states
    float m_tileAnimScale[5] {1.0f, 1.0f, 1.0f, 1.0f, 1.0f};
    float m_tabTransitionAlpha {255.0f};
    float m_buttonPressAnim {0.0f};
    float m_gearAngle {0.0f};
    float m_downloadArrowBob {0.0f};
    float m_equalizerHeights[3] {18.0f, 26.0f, 16.0f};
    float m_glowPulse {1.0f};
    float m_spinnerAngle {0.0f};
    float m_previewFadeAlpha {0.0f};
    float m_smoothCatalogSelY {136.0f};
    float m_smoothVideoIconsSelY {136.0f};
    float m_smoothMyGamesSelY {105.0f};
    float m_smoothDownloadsSelY {160.0f};
    float m_smoothSettingsSelY {236.0f};

    // Tab Icon Textures (160x160 Nano Banana 3D Glass) + OLED Ambient Background
    SDL_Texture* m_tabIconTextures[5] {nullptr, nullptr, nullptr, nullptr, nullptr};
    SDL_Texture* m_ambientBgTexture{nullptr};
    bool m_sdlInitialized{false};
    std::set<std::string> m_installedIconTitleIds;

    // Home Dashboard State
    int m_homeFocusedTile{0}; // 0: Catalog, 1: VideoIcons, 2: MyGames, 3: Downloads, 4: Settings

    // Selection & Scroll state
    int m_myGamesSelectedIndex{0};
    int m_myGamesScrollOffset{0};
    int m_selectedVariantIndex{0};
    int m_variantScrollOffset{0};

    // Catalog Categories & View state
    CatalogViewMode m_catalogViewMode{CatalogViewMode::Categories};
    int m_categorySelectedIndex{0};
    std::string m_activeCategoryName{"Весь каталог"};
    int m_catalogSelectedIndex{0};
    int m_catalogScrollOffset{0};
    CatalogSortMode m_catalogSortMode{CatalogSortMode::Default};
    std::string m_catalogSearchQuery;
    std::vector<GameCatalogEntry> m_filteredCatalogGames;
    std::map<std::string, int> m_catalogVariantIdx;
    bool m_catalogDockDirty{false};
    uint32_t m_lastCatalogMoveTime{0};
    std::string m_catalogDockCurrentKey;

    // Video Icons State (Stage 5)
    std::vector<GameCatalogEntry> m_videoIconsCatalog;
    std::vector<GameCatalogEntry> m_filteredVideoIcons;
    int m_videoIconsSelectedIndex{0};
    int m_videoIconsScrollOffset{0};
    std::string m_videoIconsSearchQuery;
    int m_videoIconsFilterMode{0}; // 0: All, 1: Installed, 2: Not Installed
    std::map<std::string, int> m_videoIconVariantIdx;
    bool m_videoIconDockDirty{false};
    uint32_t m_lastVideoIconMoveTime{0};
    SDL_Texture* m_videoIconDockTexture{nullptr};
    std::string m_videoIconDockCurrentKey;
    std::string m_pendingVideoIconDockThumb;
    std::string m_pendingVideoIconDockVideo;
    std::atomic<bool> m_videoIconDockLoading{false};
    std::atomic<bool> m_videoIconDockVideoDownloading{false};

    // Row 70x70 Mini-Thumbnails Cache (LRU) & Non-Blocking Prefetcher
    struct RowThumbEntry {
        SDL_Texture* texture{nullptr};
        uint32_t lastUsedFrame{0};
    };
    std::map<std::string, RowThumbEntry> m_rowThumbTextures;
    std::set<std::string> m_failedRowThumbs;
    std::set<std::string> m_knownMissingThumbs;
    std::thread m_rowThumbThread;
    std::atomic<bool> m_rowThumbBusy{false};
    std::atomic<bool> m_cancelRowThumb{false};
    std::mutex m_rowThumbMutex;
    std::string m_pendingRowThumbKey;
    std::string m_pendingRowThumbPath;
    std::string m_queuedRowThumbKey;
    std::string m_queuedRowThumbUrl;
    std::string m_queuedRowThumbDest;

    int m_settingsSelectedIndex{0};

    // Dialog state
    DialogType m_activeDialog{DialogType::None};
    std::string m_dialogTitle;
    std::string m_dialogMessage;
    int m_dialogFocus{0}; // 0 = Confirm, 1 = Cancel
    std::string m_pendingActionTitleId;
    Variant m_pendingActionVariant;

    std::string m_statusNotification;
    int m_notificationFramesRemaining{0};

    // Thread-safe async catalog fetching
    std::thread m_catalogThread;
    std::atomic<bool> m_isFetchingCatalog{false};
    std::atomic<bool> m_catalogFetchDone{false};
    std::string m_fetchedJson;
    std::string m_fetchError;
    bool m_fetchSuccess{false};
    std::mutex m_catalogMutex;

    // Thread-safe async NRO updating
    std::thread m_nroUpdateThread;
    std::atomic<bool> m_isUpdatingNro{false};
    std::atomic<bool> m_nroUpdateDone{false};
    std::string m_nroUpdateError;
    std::string m_nroUpdateLatestVer;
    bool m_nroUpdateSuccess{false};
    std::mutex m_nroMutex;
    std::atomic<uint64_t> m_nroUpdateBytesDownloaded{0};
    std::atomic<uint64_t> m_nroUpdateTotalBytes{0};

    // Thread-safe async startup update check
    bool m_startupUpdateChecked{false};
    bool m_startupCatalogFetched{false};
    std::thread m_startupUpdateThread;
    std::atomic<bool> m_isCheckingUpdateStartup{false};
    std::atomic<bool> m_startupUpdateDone{false};
    std::string m_startupUpdateLatestVer;
    std::string m_startupUpdateReleaseNotes;
    std::mutex m_startupUpdateMutex;

    // Thread-safe async download queue processing (addressed by stable seqId, never shifting vector index)
    void processSingleDownloadTask(uint64_t taskSeqId);
    std::atomic<uint64_t> m_nextTaskSeqId{1};
    std::atomic<bool> m_cancelAllNet{false};
    std::atomic<uint64_t> m_previewGen{0};
    std::atomic<uint64_t> m_collectionGen{0};
    std::thread m_queueThread;
    std::atomic<bool> m_isProcessingQueue{false};
    std::atomic<bool> m_cancelQueue{false};
    std::atomic<bool> m_queueTaskFinished{false};
    mutable std::mutex m_queueMutex;
    int m_downloadsSelectedIndex{0};
    int m_downloadsScrollOffset{0};

    // MyGames two-pane navigation & Fullscreen Preview
    MyGamesPane m_myGamesActivePane{MyGamesPane::GamesList};
    bool m_isFullscreenPreview{false};
    bool m_previewShowSwitchHud{false};
    SDL_Texture* m_previewTexture{nullptr};
    std::string m_previewCurrentVariantId;
    std::string m_pendingPreviewFileToLoad;
    std::atomic<bool> m_previewLoading{false};
    std::thread m_previewThread;
    std::atomic<bool> m_cancelPreview{false};
    std::atomic<bool> m_previewWorkerBusy{false};
    std::atomic<uint64_t> m_previewDownloadBytes{0};
    std::atomic<uint64_t> m_previewDownloadTotal{0};
    bool m_previewTransferQueued{false};
    std::string m_queuedPreviewThumbUrl;
    std::string m_queuedPreviewVideoUrl;
    std::string m_queuedPreviewThumbFile;
    std::string m_queuedPreviewVidFile;
    std::string m_queuedPreviewKey;
    bool m_queuedPreviewIsIcon{false};
    std::mutex m_previewMutex;

    // Live Video Playback inside Fullscreen Preview, Collection Browser & VideoIcons Dock
    VideoPlayer m_videoPlayer;
    std::string m_pendingVideoToOpen;
    std::atomic<bool> m_videoDownloading{false};

    // Unified Fullscreen Preview metadata (for both MyGames & Catalog tabs)
    std::string m_previewTitleId;
    std::string m_previewGameName;
    std::vector<Variant> m_previewVariants;
    int m_previewVariantIndex{0};
    bool m_previewIsGameInstalled{false};
    bool m_previewHasInstalledCover{false};
    bool m_previewIsIconSquare{false};
    std::string m_previewInstalledVariantId;
    uint64_t m_previewInstalledCoverSizeBytes{0};
    std::string m_previewInstalledCoverPath;

    uint32_t m_lastStickScrollTime{0};

    // Local recordings browser (Feature 3)
    bool m_isRecordingsBrowserOpen{false};
    std::vector<LocalRecording> m_localRecordings;
    int m_recordingsSelectedIndex{0};
    int m_recordingsScrollOffset{0};
    std::string m_recordingsTargetTitleId;
    std::string m_recordingsTargetGameName;
    std::string m_pendingRecordingToInstallPath;
    std::string m_pendingRecordingToInstallName;

    // Game Picker state (Assign background to any installed game)
    bool m_isGamePickerOpen{false};
    int m_gamePickerSelectedIndex{0};
    int m_gamePickerScrollOffset{0};
    uint32_t m_gamePickerOpenedAt{0};
    Variant m_gamePickerPendingVariant;
    std::string m_gamePickerSourceGameName;

    // Collection / Variant Browser state
    bool m_isCollectionBrowserOpen{false};
    bool m_collectionPreviewIconMode{false};
    GameCatalogEntry m_collectionEntry;
    std::string m_collectionTitleId;
    std::string m_collectionMediaTitleId;
    std::string m_collectionGameName;
    std::vector<Variant> m_collectionVariants;
    int m_collectionSelectedIndex{0};
    int m_collectionScrollOffset{0};
    uint32_t m_collectionOpenedAt{0};
    bool m_collectionPreviewDirty{false};
    uint32_t m_lastCollectionMoveTime{0};
    SDL_Texture* m_collectionThumbTexture{nullptr};
    std::string m_collectionCurrentThumbVariantId;
    std::string m_pendingCollectionThumbToLoad;
    std::string m_pendingCollectionVideoToOpen;
    std::atomic<bool> m_collectionThumbLoading{false};
    std::atomic<bool> m_collectionVideoDownloading{false};
    std::thread m_collectionThumbThread;
    std::atomic<bool> m_cancelCollectionThumb{false};
    std::atomic<bool> m_collectionWorkerBusy{false};
    std::atomic<uint64_t> m_collectionDownloadBytes{0};
    std::atomic<uint64_t> m_collectionDownloadTotal{0};
    bool m_collectionTransferQueued{false};
    std::string m_queuedCollThumbUrl;
    std::string m_queuedCollVideoUrl;
    std::string m_queuedCollThumbFile;
    std::string m_queuedCollVidFile;
    std::string m_queuedCollKey;
    bool m_queuedCollIsIcon{false};
    bool m_queuedCollForDock{false};
    std::mutex m_collectionThumbMutex;

    // Integrity check state (Feature 5)
    std::vector<IntegrityIssue> m_detectedIntegrityIssues;
    int m_lastIntegrityTotalChecked{0};

    // State transition debouncing to protect against rapid multi-dispatches
    uint32_t m_previewOpenedAt{0};
    uint32_t m_dialogOpenedAt{0};
    uint32_t m_recordingsOpenedAt{0};
    uint32_t m_lastTabSwitchTime{0};
    uint32_t m_lastTriggerTime{0};

    // Feature 1: Favorites
    std::set<std::string> m_favoriteKeys;

    // Feature 6: Storage Stats
    StorageStats m_storageStats;

    // Feature 7: Batch Selection
    std::set<std::string> m_batchSelectedTitleIds;

    // Unified Action Sheet [X], Alpha-Jump, MyGames Filter/Search, Forwarder Link & Auto-Rotation (v1.5.0)
    bool m_isActionSheetOpen{false};
    uint32_t m_actionSheetOpenedAt{0};
    std::string m_actionSheetTitle;
    std::string m_actionSheetSubtitle;
    std::vector<ActionSheetItem> m_actionSheetItems;
    int m_actionSheetSelectedIndex{0};

    std::string m_alphaJumpText;
    int m_alphaJumpFrames{0};
    uint32_t m_lastRightStickTime{0};

    std::string m_myGamesSearchQuery;
    int m_myGamesFilterMode{0}; // 0: All, 1: With Cover, 2: Missing Cover, 3: New on Console
    std::vector<int> m_filteredMyGamesIndices;

    std::string m_linkingTargetTitleId;
    std::string m_linkingTargetGameName;

    std::set<std::string> m_newlyDetectedTitleIds;
    bool m_autoRotateCoversOnBoot{true};

    // Network diagnostics background thread (v1.6.0)
    std::atomic<bool> m_isRunningNetDiag{false};
    std::atomic<bool> m_netDiagDone{false};
    std::thread m_netDiagThread;
    std::mutex m_netDiagMutex;
    std::string m_netDiagReport;

    // Capacitive Touchscreen state
    bool m_touchDown{false};
    int m_touchStartX{0};
    int m_touchStartY{0};
    int m_touchLastX{0};
    int m_touchLastY{0};
    uint32_t m_touchStartTime{0};
    bool m_isTouchDragging{false};
    int m_touchDragAccumulator{0};
    SDL_FingerID m_activeFingerId{0};
};

} // namespace ui
} // namespace h3h
