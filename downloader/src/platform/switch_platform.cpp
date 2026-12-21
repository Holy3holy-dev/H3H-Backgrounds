#include "platform/platform_interface.hpp"
#include "core/config.hpp"
#include "core/installer.hpp"

#ifdef __SWITCH__
#include <switch.h>
#include <curl/curl.h>
#include <sys/statvfs.h>
#include <sys/stat.h>
#include <cstdio>
#include <cstring>
#include <iomanip>
#include <sstream>
#include <chrono>
#include <filesystem>
#include <mutex>
#include <zlib.h>

namespace h3h {

namespace {

static std::mutex g_curlShareMutexes[8];

static void curlShareLockCb(CURL*, curl_lock_data data, curl_lock_access, void*) {
    int idx = static_cast<int>(data);
    if (idx >= 0 && idx < 8) {
        g_curlShareMutexes[idx].lock();
    }
}

static void curlShareUnlockCb(CURL*, curl_lock_data data, void*) {
    int idx = static_cast<int>(data);
    if (idx >= 0 && idx < 8) {
        g_curlShareMutexes[idx].unlock();
    }
}

struct ThreadLocalCurl {
    CURL* handle{nullptr};
    ~ThreadLocalCurl() {
        if (handle) {
            curl_easy_cleanup(handle);
            handle = nullptr;
        }
    }
    CURL* acquire(CURLSH* share) {
        if (!handle) {
            handle = curl_easy_init();
        } else {
            curl_easy_reset(handle);
        }
        if (handle && share) {
            curl_easy_setopt(handle, CURLOPT_SHARE, share);
        }
        return handle;
    }
};

static CURL* getThreadCurlHandle(CURLSH* share) {
    thread_local ThreadLocalCurl tlCurl;
    return tlCurl.acquire(share);
}

size_t curlStringWriteCallback(char* ptr, size_t size, size_t nmemb, void* userdata) {
    if (!userdata || !ptr) return 0;
    auto* buf = static_cast<std::string*>(userdata);
    size_t totalBytes = size * nmemb;
    // Защита от OOM в Applet Mode: ограничиваем ответ 24 МБ
    if (buf->size() + totalBytes > 24 * 1024 * 1024) {
        return 0;
    }
    buf->append(ptr, totalBytes);
    return totalBytes;
}

int curlCancelOnlyProgressCallback(void* clientp, curl_off_t, curl_off_t, curl_off_t, curl_off_t) {
    const auto* cancel = static_cast<const std::atomic<bool>*>(clientp);
    if (cancel && cancel->load()) {
        return 1;
    }
    return 0;
}

struct DownloadProgressContext {
    FILE* fp{nullptr};
    ProgressCallback callback;
    const std::atomic<bool>* cancel{nullptr};
    std::chrono::steady_clock::time_point startTime;
    uint64_t initialOffset{0};
};

size_t curlFileWriteCallback(char* ptr, size_t size, size_t nmemb, void* userdata) {
    if (!userdata || !ptr) return 0;
    auto* ctx = static_cast<DownloadProgressContext*>(userdata);
    if (ctx->cancel && ctx->cancel->load()) {
        return 0; // Immediate abort on packet boundary
    }
    if (!ctx->fp) return 0;
    return fwrite(ptr, size, nmemb, ctx->fp);
}

int curlXferProgressCallback(void* clientp, curl_off_t dltotal, curl_off_t dlnow, curl_off_t, curl_off_t) {
    auto* ctx = static_cast<DownloadProgressContext*>(clientp);
    if (!ctx) return 0;

    if (ctx->cancel && ctx->cancel->load()) {
        return 1; // Abort transfer
    }

    if (ctx->callback && (dlnow > 0 || ctx->initialOffset > 0)) {
        auto now = std::chrono::steady_clock::now();
        double elapsedSec = std::chrono::duration<double>(now - ctx->startTime).count();
        double speed = elapsedSec > 0.0 ? static_cast<double>(dlnow) / elapsedSec : 0.0;
        uint64_t currentBytes = ctx->initialOffset + static_cast<uint64_t>(dlnow);
        uint64_t totalBytes = dltotal > 0 ? (ctx->initialOffset + static_cast<uint64_t>(dltotal)) : 0;
        ctx->callback(currentBytes, totalBytes, speed);
    }
    return 0;
}

} // namespace

class SwitchPlatform : public IPlatform {
public:
    SwitchPlatform() = default;
    ~SwitchPlatform() override {
        shutdown();
    }

    bool initialize() override {
        Result rc = nsInitialize();
        if (R_FAILED(rc)) {
            return false;
        }
        m_nsInitialized = true;

        rc = psmInitialize();
        if (R_SUCCEEDED(rc)) {
            m_psmInitialized = true;
        }

        rc = nifmInitialize(NifmServiceType_User);
        if (R_SUCCEEDED(rc)) {
            m_nifmInitialized = true;
        }

        // Initialize BSD socket service with high-performance buffer configuration
        // (Uses 1 MB rx / 2 MB max rx window, matching DBI & Tinfoil network performance)
        SocketInitConfig sockConf = {
            .tcp_tx_buf_size = 0x40000,          // 256 KB
            .tcp_rx_buf_size = 0x100000,         // 1 MB
            .tcp_tx_buf_max_size = 0x200000,     // 2 MB
            .tcp_rx_buf_max_size = 0x200000,     // 2 MB
            .udp_tx_buf_size = 0x2400,
            .udp_rx_buf_size = 0xA500,
            .sb_efficiency = 4,
            .num_bsd_sessions = 3,
            .bsd_service_type = BsdServiceType_Auto,
        };
        rc = socketInitialize(&sockConf);
        if (R_FAILED(rc)) {
            // Fallback to default if memory allocation fails in restricted modes
            rc = socketInitializeDefault();
        }
        if (R_SUCCEEDED(rc)) {
            m_socketInitialized = true;
        }

        rc = plInitialize(PlServiceType_User);
        if (R_SUCCEEDED(rc)) {
            m_plInitialized = true;
        }

        rc = romfsInit();
        if (R_SUCCEEDED(rc)) {
            m_romfsInitialized = true;
        }

        if (curl_global_init(CURL_GLOBAL_DEFAULT) == CURLE_OK) {
            m_curlInitialized = true;
            m_curlShare = curl_share_init();
            if (m_curlShare) {
                curl_share_setopt(m_curlShare, CURLSHOPT_LOCKFUNC, curlShareLockCb);
                curl_share_setopt(m_curlShare, CURLSHOPT_UNLOCKFUNC, curlShareUnlockCb);
                curl_share_setopt(m_curlShare, CURLSHOPT_SHARE, CURL_LOCK_DATA_DNS);
                curl_share_setopt(m_curlShare, CURLSHOPT_SHARE, CURL_LOCK_DATA_SSL_SESSION);
                curl_share_setopt(m_curlShare, CURLSHOPT_SHARE, CURL_LOCK_DATA_COOKIE);
            }
        }

        // Initialize capacitive touchscreen HID polling in libnx
        hidInitializeTouchScreen();

        m_initialized = true;
        return true;
    }

    void shutdown() override {
        if (m_curlShare) {
            curl_share_cleanup(m_curlShare);
            m_curlShare = nullptr;
        }
        if (m_curlInitialized) {
            curl_global_cleanup();
            m_curlInitialized = false;
        }
        if (m_romfsInitialized) {
            romfsExit();
            m_romfsInitialized = false;
        }
        if (m_plInitialized) {
            plExit();
            m_plInitialized = false;
        }
        if (m_socketInitialized) {
            socketExit();
            m_socketInitialized = false;
        }
        if (m_nifmInitialized) {
            nifmExit();
            m_nifmInitialized = false;
        }
        if (m_psmInitialized) {
            psmExit();
            m_psmInitialized = false;
        }
        if (m_nsInitialized) {
            nsExit();
            m_nsInitialized = false;
        }
        m_initialized = false;
    }

    void releaseRomfs() override {
        if (m_romfsInitialized) {
            romfsExit();
            m_romfsInitialized = false;
        }
    }

    void restoreRomfs() override {
        if (!m_romfsInitialized) {
            Result rc = romfsInit();
            if (R_SUCCEEDED(rc)) {
                m_romfsInitialized = true;
            }
        }
    }

    bool listInstalledTitles(std::vector<InstalledTitle>& outTitles) override {
        outTitles.clear();
        s32 offset = 0;
        const s32 batchSize = 32;

        std::string coversDir = getCoversDirectory();

        while (true) {
            NsApplicationRecord records[batchSize];
            s32 count = 0;
            Result rc = nsListApplicationRecord(records, batchSize, offset, &count);
            if (R_FAILED(rc) || count == 0) {
                break;
            }

            for (s32 i = 0; i < count; ++i) {
                uint64_t appId = records[i].application_id;

                std::ostringstream ss;
                ss << std::hex << std::uppercase << std::setfill('0') << std::setw(16) << appId;
                std::string titleIdStr = ss.str();

                InstalledTitle title;
                title.titleIdNumeric = appId;
                title.titleId = titleIdStr;
                title.name = "Unknown Game";
                title.author = "Unknown Publisher";

                // Load NACP metadata (heap-allocated to prevent Switch stack overflow)
                auto controlData = std::make_unique<NsApplicationControlData>();
                size_t actualSize = 0;
                rc = nsGetApplicationControlData(
                    NsApplicationControlSource_Storage,
                    appId,
                    controlData.get(),
                    sizeof(NsApplicationControlData),
                    &actualSize
                );

                if (R_SUCCEEDED(rc)) {
                    NacpLanguageEntry* langEntry = nullptr;
                    rc = nacpGetLanguageEntry(&controlData->nacp, &langEntry);
                    if (R_SUCCEEDED(rc) && langEntry) {
                        title.name = langEntry->name;
                        title.author = langEntry->author;
                    }
                    // Не копируем 256x256 JPEG iconBytes (10-30 МБ RAM для 200+ игр), т.к. UI использует превью каталога
                }

                // Multi-cover variant detection
                title.installedCoverVariants = Installer::findInstalledCoverVariants(coversDir, titleIdStr);
                title.installedCoversCount = static_cast<int>(title.installedCoverVariants.size());
                if (!title.installedCoverVariants.empty()) {
                    title.hasInstalledCover = true;
                    bool foundActive = false;
                    for (const auto& var : title.installedCoverVariants) {
                        if (var.isActive) {
                            title.installedCoverPath = var.filePath;
                            title.installedCoverSizeBytes = var.sizeBytes;
                            foundActive = true;
                            break;
                        }
                    }
                    if (!foundActive) {
                        title.installedCoverPath = title.installedCoverVariants[0].filePath;
                        title.installedCoverSizeBytes = title.installedCoverVariants[0].sizeBytes;
                    }
                    title.status = CoverStatus::Installed;
                } else {
                    title.hasInstalledCover = false;
                    title.status = CoverStatus::NoCover;
                }

                // Check backup
                std::string backupPath;
                uint64_t backupSize = 0;
                if (Installer::findExistingBackup(coversDir, titleIdStr, backupPath, backupSize)) {
                    title.hasBackup = true;
                    title.backupPath = backupPath;
                    title.backupSizeBytes = backupSize;
                }

                outTitles.push_back(std::move(title));
            }

            offset += count;
            if (count < batchSize) break;
        }

        return true;
    }

    bool loadTitleIcon(uint64_t titleIdNumeric, std::vector<uint8_t>& outJpeg) override {
        auto controlData = std::make_unique<NsApplicationControlData>();
        size_t actualSize = 0;
        Result rc = nsGetApplicationControlData(
            NsApplicationControlSource_Storage,
            titleIdNumeric,
            controlData.get(),
            sizeof(NsApplicationControlData),
            &actualSize
        );

        if (R_SUCCEEDED(rc) && actualSize > sizeof(controlData->nacp)) {
            size_t iconSize = actualSize - sizeof(controlData->nacp);
            outJpeg.assign(controlData->icon, controlData->icon + iconSize);
            return true;
        }
        return false;
    }

    SystemInfo getSystemInfo() override {
        SystemInfo info;
        info.coversDir = getCoversDirectory();

        // Applet Mode check
        AppletType appletType = appletGetAppletType();
        info.isAppletMode = (appletType == AppletType_LibraryApplet || appletType == AppletType_SystemApplet);

        // SD Card Storage Space
        struct statvfs vfs;
        if (statvfs("sdmc:/", &vfs) == 0) {
            info.freeStorageBytes = static_cast<uint64_t>(vfs.f_bavail) * vfs.f_frsize;
            info.totalStorageBytes = static_cast<uint64_t>(vfs.f_blocks) * vfs.f_frsize;
        }

        // Battery
        u32 battPercent = 100;
        PsmChargerType charger = PsmChargerType_Unconnected;
        if (R_SUCCEEDED(psmGetBatteryChargePercentage(&battPercent))) {
            info.batteryPercent = static_cast<int>(battPercent);
        }
        if (R_SUCCEEDED(psmGetChargerType(&charger))) {
            info.isCharging = (charger != PsmChargerType_Unconnected);
        }

        // Network
        NifmInternetConnectionType connType = NifmInternetConnectionType_WiFi;
        u32 wifiStrength = 0;
        NifmInternetConnectionStatus connStatus = NifmInternetConnectionStatus_ConnectingUnknown1;
        if (R_SUCCEEDED(nifmGetInternetConnectionStatus(&connType, &wifiStrength, &connStatus))) {
            info.isNetworkConnected = (connStatus == NifmInternetConnectionStatus_Connected);
        } else {
            // If nifm check fails, assume true so curl can attempt connection
            info.isNetworkConnected = true;
        }

        return info;
    }

    std::string getRecordingsDirectory() override {
        return Config::DEFAULT_SWITCH_RECORDINGS_DIR;
    }

    std::string getCoversDirectory() override {
        return Config::DEFAULT_SWITCH_COVERS_DIR;
    }

    std::string getIconsDirectory() override {
        return Config::DEFAULT_SWITCH_ICONS_DIR;
    }

    std::string getAppDirectory() override {
        return Config::DEFAULT_SWITCH_APP_DIR;
    }

    bool fetchCatalog(
        const std::string& url,
        std::string& outJson,
        std::string& outError,
        const std::atomic<bool>* cancelRequested = nullptr
    ) override {
        if (!m_socketInitialized) {
            outError = "Сетевой сервис не инициализирован (проверьте настройки сети / Wi-Fi)";
            return false;
        }

        CURL* curl = getThreadCurlHandle(m_curlShare);
        if (!curl) {
            outError = "Failed to initialize CURL context";
            return false;
        }

        // Цепочка быстрых зеркал (.gz сначала, с приоритетом raw -> Fastly -> GCore -> jsDelivr)
        const bool isVersionCheck = (url.find("version.json") != std::string::npos);
        std::vector<std::string> endpoints;
        if (url == Config::DEFAULT_CATALOG_URL) {
            endpoints.push_back(Config::DEFAULT_CATALOG_MIN_GZ_URL);
            endpoints.push_back(Config::CATALOG_MIN_GZ_MIRROR_FASTLY);
            endpoints.push_back(Config::CATALOG_MIN_GZ_MIRROR_GCORE);
            endpoints.push_back(Config::CATALOG_MIN_GZ_MIRROR_CDN);
            endpoints.push_back(Config::DEFAULT_CATALOG_MIN_URL);
            endpoints.push_back(Config::CATALOG_MIRROR_FASTLY);
        } else {
            endpoints.push_back(url);
            if (isVersionCheck) {
                endpoints.push_back(Config::VERSION_CHECK_MIRROR_FASTLY);
                endpoints.push_back(Config::VERSION_CHECK_MIRROR_GCORE);
                endpoints.push_back(Config::VERSION_CHECK_MIRROR_CDN);
            }
        }

        auto describeCurlError = [](CURLcode code) -> std::string {
            switch (code) {
                case CURLE_COULDNT_RESOLVE_HOST: return "Не найден DNS (проверьте Wi-Fi / 90DNS)";
                case CURLE_COULDNT_CONNECT:      return "Нет подключения к серверу";
                case CURLE_OPERATION_TIMEDOUT:   return "Таймаут ожидания сервера";
                case CURLE_SSL_CONNECT_ERROR:
                case CURLE_PEER_FAILED_VERIFICATION: return "Ошибка TLS/SSL соединения";
                case CURLE_RECV_ERROR:           return "Обрыв передачи данных";
                default:                         return std::string("Сеть: ") + curl_easy_strerror(code);
            }
        };

        std::string lastFailureReason;

        for (size_t epIdx = 0; epIdx < endpoints.size(); ++epIdx) {
            if (cancelRequested && cancelRequested->load()) {
                outError = "Запрос отменён";
                return false;
            }
            const auto& currentUrl = endpoints[epIdx];
            std::string responseBuffer;

            curl_easy_reset(curl);
            if (m_curlShare) {
                curl_easy_setopt(curl, CURLOPT_SHARE, m_curlShare);
            }

            curl_easy_setopt(curl, CURLOPT_URL, currentUrl.c_str());
            curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
            curl_easy_setopt(curl, CURLOPT_SSL_VERIFYPEER, 0L);
            curl_easy_setopt(curl, CURLOPT_SSL_VERIFYHOST, 0L);
            curl_easy_setopt(curl, CURLOPT_FOLLOWLOCATION, 1L);
            curl_easy_setopt(curl, CURLOPT_IPRESOLVE, CURL_IPRESOLVE_V4);
            curl_easy_setopt(curl, CURLOPT_DNS_CACHE_TIMEOUT, 3600L);
            // Быстрые таймауты, чтобы интерфейс никогда не зависал на минуты при недоступном зеркале
            curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT, isVersionCheck ? 6L : 8L);
            curl_easy_setopt(curl, CURLOPT_TIMEOUT, isVersionCheck ? 12L : 22L);
            // Transparent gzip/deflate decompression reduces raw JSON size 5-8x
            curl_easy_setopt(curl, CURLOPT_ACCEPT_ENCODING, "");
            curl_easy_setopt(curl, CURLOPT_BUFFERSIZE, 64 * 1024L);
            curl_easy_setopt(curl, CURLOPT_TCP_NODELAY, 1L);
            curl_easy_setopt(curl, CURLOPT_TCP_KEEPALIVE, 1L);
            curl_easy_setopt(curl, CURLOPT_USERAGENT, "Mozilla/5.0 (Nintendo Switch; ShareApplet) AppleWebKit/609.4 (KHTML, like Gecko) NF/6.0.2.22.5 NintendoBrowser/5.1.0.22474");

            typedef size_t (*CurlWriteFn)(char*, size_t, size_t, void*);
            CurlWriteFn writeFn = curlStringWriteCallback;
            curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, writeFn);
            curl_easy_setopt(curl, CURLOPT_WRITEDATA, &responseBuffer);
            if (cancelRequested) {
                curl_easy_setopt(curl, CURLOPT_XFERINFOFUNCTION, curlCancelOnlyProgressCallback);
                curl_easy_setopt(curl, CURLOPT_XFERINFODATA, const_cast<std::atomic<bool>*>(cancelRequested));
                curl_easy_setopt(curl, CURLOPT_NOPROGRESS, 0L);
            }

            CURLcode res = curl_easy_perform(curl);
            long httpCode = 0;
            curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &httpCode);
            curl_easy_setopt(curl, CURLOPT_WRITEDATA, nullptr);
            curl_easy_setopt(curl, CURLOPT_XFERINFODATA, nullptr);
            curl_easy_setopt(curl, CURLOPT_NOPROGRESS, 1L);

            if (cancelRequested && cancelRequested->load()) {
                outError = "Запрос отменён";
                return false;
            }

            if (res != CURLE_OK) {
                lastFailureReason = describeCurlError(res);
                continue;
            }

            if (httpCode != 200) {
                lastFailureReason = "HTTP " + std::to_string(httpCode);
                continue;
            }

            if (responseBuffer.empty()) {
                lastFailureReason = "Пустой ответ сервера";
                continue;
            }

            // Transparently inflate binary .gz payload if server returned raw gzip magic (0x1F 0x8B)
            if (responseBuffer.size() >= 2 &&
                static_cast<unsigned char>(responseBuffer[0]) == 0x1F &&
                static_cast<unsigned char>(responseBuffer[1]) == 0x8B) {
                z_stream zs{};
                if (inflateInit2(&zs, 16 + MAX_WBITS) == Z_OK) {
                    zs.next_in = reinterpret_cast<Bytef*>(responseBuffer.data());
                    zs.avail_in = static_cast<uInt>(responseBuffer.size());
                    std::string decompressed;
                    decompressed.reserve(std::min<size_t>(responseBuffer.size() * 6, 12 * 1024 * 1024));
                    std::vector<char> chunk(65536);
                    int zret = Z_OK;
                    bool overflowed = false;
                    while (zret == Z_OK) {
                        zs.next_out = reinterpret_cast<Bytef*>(chunk.data());
                        zs.avail_out = static_cast<uInt>(chunk.size());
                        zret = inflate(&zs, 0);
                        size_t have = chunk.size() - zs.avail_out;
                        if (have > 0) {
                            if (decompressed.size() + have > 24 * 1024 * 1024) {
                                overflowed = true;
                                break;
                            }
                            decompressed.append(chunk.data(), have);
                        }
                    }
                    inflateEnd(&zs);
                    if (!overflowed && zret == Z_STREAM_END && !decompressed.empty()) {
                        responseBuffer = std::move(decompressed);
                    } else {
                        lastFailureReason = "Ошибка распаковки сжатого индекса (.gz)";
                        continue;
                    }
                }
            }

            // Quick check: does the response look like JSON?
            // Skip leading whitespace and UTF-8 BOM
            size_t startPos = 0;
            if (responseBuffer.size() >= 3 &&
                static_cast<unsigned char>(responseBuffer[0]) == 0xEF &&
                static_cast<unsigned char>(responseBuffer[1]) == 0xBB &&
                static_cast<unsigned char>(responseBuffer[2]) == 0xBF) {
                startPos = 3;
            }
            while (startPos < responseBuffer.size() &&
                   (responseBuffer[startPos] == ' ' || responseBuffer[startPos] == '\t' ||
                    responseBuffer[startPos] == '\r' || responseBuffer[startPos] == '\n')) {
                startPos++;
            }

            if (startPos < responseBuffer.size() && responseBuffer[startPos] == '<') {
                lastFailureReason = "Сервер вернул HTML-страницу (блокировка сети или captive portal)";
                continue;
            }

            if (startPos >= responseBuffer.size() || (responseBuffer[startPos] != '{' && responseBuffer[startPos] != '[')) {
                lastFailureReason = "Ответ сервера не начинается с объекта JSON";
                continue;
            }

            // Check end of response (ensure transfer was not truncated mid-stream)
            size_t endPos = responseBuffer.size();
            while (endPos > startPos &&
                   (responseBuffer[endPos - 1] == ' ' || responseBuffer[endPos - 1] == '\t' ||
                    responseBuffer[endPos - 1] == '\r' || responseBuffer[endPos - 1] == '\n')) {
                endPos--;
            }

            if (endPos <= startPos || (responseBuffer[endPos - 1] != '}' && responseBuffer[endPos - 1] != ']')) {
                lastFailureReason = "Неполный ответ сервера (обрыв соединения во время передачи JSON)";
                continue;
            }

            // Не делаем избыточный повторный nlohmann::json::parse() (~65 МБ RAM в Applet Mode):
            // валидность границ + структуры проверяется однократно в CatalogManager::loadFromJsonString.
            outJson = std::move(responseBuffer);
            return true;
        }

        outError = "Не удалось загрузить данные (последняя ошибка: " + lastFailureReason + ")";
        return false;
    }

    bool downloadFile(
        const std::string& url,
        const std::string& destPath,
        ProgressCallback progress,
        const std::atomic<bool>& cancelRequested,
        std::string& outError
    ) override {
        if (!m_socketInitialized) {
            outError = "Network services not available (socket error)";
            return false;
        }

        // Ensure parent directories exist before opening file
        size_t lastSlash = destPath.find_last_of("/\\");
        if (lastSlash != std::string::npos) {
            std::string parentDir = destPath.substr(0, lastSlash);
            if (!parentDir.empty()) {
                std::error_code ec;
                std::filesystem::create_directories(parentDir, ec);
            }
        }

        // Transform Google Drive indirect links to direct drive.usercontent.google.com links
        // to bypass the slow 303 redirect and avoid double TLS handshakes:
        std::string effectiveUrl = url;
        if (effectiveUrl.find("drive.google.com") != std::string::npos && effectiveUrl.find("/thumbnail") == std::string::npos) {
            size_t idPos = effectiveUrl.find("id=");
            if (idPos != std::string::npos) {
                std::string fileId = effectiveUrl.substr(idPos + 3);
                size_t ampPos = fileId.find('&');
                if (ampPos != std::string::npos) {
                    fileId = fileId.substr(0, ampPos);
                }
                if (!fileId.empty()) {
                    effectiveUrl = "https://drive.usercontent.google.com/download?id=" + fileId + "&export=download";
                }
            }
        }

        const bool isThumbnailRequest =
            (effectiveUrl.find("/thumbnail") != std::string::npos) ||
            (effectiveUrl.find("/previews/") != std::string::npos) ||
            (effectiveUrl.size() >= 4 && effectiveUrl.substr(effectiveUrl.size() - 4) == ".jpg");

        // Цепочка кандидатов: для превью H3H-Media-Storage добавляем CDN-зеркала Fastly и GCore!
        std::vector<std::string> candidateUrls;
        candidateUrls.push_back(effectiveUrl);
        static const std::string kRawMediaPrefix = "https://raw.githubusercontent.com/Holy3holy-dev/H3H-Media-Storage/main/";
        if (effectiveUrl.rfind(kRawMediaPrefix, 0) == 0) {
            std::string relPath = effectiveUrl.substr(kRawMediaPrefix.size());
            candidateUrls.push_back("https://fastly.jsdelivr.net/gh/Holy3holy-dev/H3H-Media-Storage@main/" + relPath);
            candidateUrls.push_back("https://gcore.jsdelivr.net/gh/Holy3holy-dev/H3H-Media-Storage@main/" + relPath);
        }

        const int maxRetriesPerUrl = isThumbnailRequest ? 1 : 2;
        bool success = false;
        std::string lastError;

        for (size_t uIdx = 0; uIdx < candidateUrls.size() && !success; ++uIdx) {
            const std::string& tryUrl = candidateUrls[uIdx];
            bool fatalHttpError = false;

            for (int attempt = 1; attempt <= maxRetriesPerUrl; ++attempt) {
                if (cancelRequested.load()) {
                    remove(destPath.c_str());
                    outError = "Загрузка отменена";
                    return false;
                }

                FILE* fp = fopen(destPath.c_str(), "wb");
                if (!fp) {
                    outError = "Не удалось открыть файл на SD: " + destPath;
                    return false;
                }

                // 256 KB memory buffer for MicroSD block writes (eliminates FAT32 SD-card write stalls)
                std::vector<char> fileBuffer(256 * 1024);
                setvbuf(fp, fileBuffer.data(), _IOFBF, fileBuffer.size());

                CURL* curl = getThreadCurlHandle(m_curlShare);
                if (!curl) {
                    fclose(fp);
                    outError = "Не удалось инициализировать CURL";
                    return false;
                }

                DownloadProgressContext ctx{fp, progress, &cancelRequested, std::chrono::steady_clock::now(), 0};

                curl_easy_setopt(curl, CURLOPT_URL, tryUrl.c_str());
                typedef size_t (*CurlFileWriteFn)(char*, size_t, size_t, void*);
                CurlFileWriteFn fileWriteFn = curlFileWriteCallback;
                curl_easy_setopt(curl, CURLOPT_WRITEFUNCTION, fileWriteFn);
                curl_easy_setopt(curl, CURLOPT_WRITEDATA, &ctx);
                curl_easy_setopt(curl, CURLOPT_NOSIGNAL, 1L);
                curl_easy_setopt(curl, CURLOPT_SSL_VERIFYPEER, 0L);
                curl_easy_setopt(curl, CURLOPT_SSL_VERIFYHOST, 0L);
                curl_easy_setopt(curl, CURLOPT_FOLLOWLOCATION, 1L);
                curl_easy_setopt(curl, CURLOPT_MAXREDIRS, 10L);
                curl_easy_setopt(curl, CURLOPT_IPRESOLVE, CURL_IPRESOLVE_V4);
                curl_easy_setopt(curl, CURLOPT_DNS_CACHE_TIMEOUT, 3600L);
                curl_easy_setopt(curl, CURLOPT_CONNECTTIMEOUT, isThumbnailRequest ? 5L : 10L);
                if (isThumbnailRequest) {
                    curl_easy_setopt(curl, CURLOPT_TIMEOUT, 12L);
                }
                curl_easy_setopt(curl, CURLOPT_BUFFERSIZE, 256 * 1024L);
                curl_easy_setopt(curl, CURLOPT_TCP_NODELAY, 1L);
                curl_easy_setopt(curl, CURLOPT_TCP_KEEPALIVE, 1L);
                curl_easy_setopt(curl, CURLOPT_COOKIEFILE, "");
                curl_easy_setopt(curl, CURLOPT_LOW_SPEED_LIMIT, 256L);
                curl_easy_setopt(curl, CURLOPT_LOW_SPEED_TIME, isThumbnailRequest ? 6L : 15L);
                curl_easy_setopt(curl, CURLOPT_USERAGENT, "Mozilla/5.0 (Nintendo Switch; ShareApplet) AppleWebKit/609.4 (KHTML, like Gecko) NF/6.0.2.22.5 NintendoBrowser/5.1.0.22474");
                curl_easy_setopt(curl, CURLOPT_XFERINFOFUNCTION, curlXferProgressCallback);
                curl_easy_setopt(curl, CURLOPT_XFERINFODATA, &ctx);
                curl_easy_setopt(curl, CURLOPT_NOPROGRESS, 0L);

                CURLcode res = curl_easy_perform(curl);
                long httpCode = 0;
                curl_easy_getinfo(curl, CURLINFO_RESPONSE_CODE, &httpCode);

                curl_easy_setopt(curl, CURLOPT_WRITEDATA, nullptr);
                curl_easy_setopt(curl, CURLOPT_XFERINFODATA, nullptr);
                curl_easy_setopt(curl, CURLOPT_NOPROGRESS, 1L);

                fflush(fp);
                fclose(fp);

                if (res == CURLE_ABORTED_BY_CALLBACK || res == CURLE_WRITE_ERROR || cancelRequested.load()) {
                    if (cancelRequested.load() || res == CURLE_ABORTED_BY_CALLBACK) {
                        remove(destPath.c_str());
                        outError = "Загрузка отменена";
                        return false;
                    }
                }

                if (res == CURLE_OK && (httpCode >= 200 && httpCode < 300)) {
                    struct stat outSt{};
                    if (stat(destPath.c_str(), &outSt) == 0 && outSt.st_size > 256) {
                        success = true;
                        break;
                    }
                    lastError = "Файл пустой или оборван при передаче";
                } else if (res != CURLE_OK) {
                    if (res == CURLE_COULDNT_RESOLVE_HOST) lastError = "Не найден DNS (проверьте Wi-Fi)";
                    else if (res == CURLE_OPERATION_TIMEDOUT) lastError = "Таймаут загрузки";
                    else if (res == CURLE_COULDNT_CONNECT) lastError = "Нет подключения к серверу";
                    else lastError = std::string("Ошибка сети: ") + curl_easy_strerror(res);
                } else {
                    lastError = "Сервер вернул HTTP " + std::to_string(httpCode);
                    // Не тратим время на бессмысленные повторы при 404/403
                    if (httpCode == 404 || httpCode == 403) {
                        fatalHttpError = true;
                        remove(destPath.c_str());
                        break;
                    }
                }

                remove(destPath.c_str());

                if (attempt < maxRetriesPerUrl && !cancelRequested.load()) {
                    svcSleepThread(400000000ULL * attempt);
                }
            }
            // Если это 404 и это был не CDN-фолбек превью, нет смысла пытаться дальше
            if (fatalHttpError && candidateUrls.size() == 1) {
                break;
            }
        }

        if (!success) {
            remove(destPath.c_str());
            outError = lastError.empty() ? "Download failed after multiple attempts" : lastError;
            return false;
        }

        return true;
    }

private:
    bool m_initialized{false};
    bool m_nsInitialized{false};
    bool m_psmInitialized{false};
    bool m_nifmInitialized{false};
    bool m_socketInitialized{false};
    bool m_plInitialized{false};
    bool m_romfsInitialized{false};
    bool m_curlInitialized{false};
    CURLSH* m_curlShare{nullptr};
};

std::unique_ptr<IPlatform> createPlatform() {
    return std::make_unique<SwitchPlatform>();
}

} // namespace h3h
#endif // __SWITCH__
