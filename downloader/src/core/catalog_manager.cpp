#include "core/catalog_manager.hpp"
#include "core/config.hpp"
#include "core/json.hpp"

#include <fstream>
#include <filesystem>
#include <algorithm>
#include <cctype>
#include <cstdio>

using json = nlohmann::json;

namespace h3h {

namespace {

std::string toLowerString(const std::string& str) {
    std::string lower = str;
    std::transform(lower.begin(), lower.end(), lower.begin(), [](unsigned char c) {
        return std::tolower(c);
    });
    return lower;
}

// Безопасные геттеры JSON: значение null или неверный тип поля никогда не уронят весь каталог
std::string safeStr(const json& obj, const char* key, const std::string& def = "") {
    auto it = obj.find(key);
    if (it != obj.end() && it->is_string()) return it->get<std::string>();
    return def;
}
int safeInt(const json& obj, const char* key, int def = 0) {
    auto it = obj.find(key);
    if (it != obj.end() && it->is_number()) return it->get<int>();
    return def;
}
uint64_t safeU64(const json& obj, const char* key, uint64_t def = 0) {
    auto it = obj.find(key);
    if (it != obj.end() && it->is_number_unsigned()) return it->get<uint64_t>();
    if (it != obj.end() && it->is_number_integer()) {
        int64_t v = it->get<int64_t>();
        return v > 0 ? static_cast<uint64_t>(v) : def;
    }
    return def;
}
double safeDouble(const json& obj, const char* key, double def = 0.0) {
    auto it = obj.find(key);
    if (it != obj.end() && it->is_number()) return it->get<double>();
    return def;
}
bool safeBool(const json& obj, const char* key, bool def = false) {
    auto it = obj.find(key);
    if (it != obj.end() && it->is_boolean()) return it->get<bool>();
    return def;
}

} // namespace

CatalogManager::CatalogManager() = default;

void CatalogManager::clear() {
    m_games.clear();
    m_titleIdIndex.clear();
    m_updatedAt.clear();
    m_totalVariantsCount = 0;
    m_hevcVariantsCount = 0;
}

std::string CatalogManager::peekUpdatedAt(const std::string& filePath) {
    std::ifstream f(filePath, std::ios::binary);
    if (!f.is_open()) return "";
    char head[512];
    f.read(head, sizeof(head));
    std::string s(head, static_cast<size_t>(f.gcount()));
    size_t pos = s.find("\"updatedAt\"");
    if (pos == std::string::npos) return "";
    size_t colon = s.find(':', pos + 11);
    if (colon == std::string::npos) return "";
    size_t q1 = s.find('"', colon + 1);
    if (q1 == std::string::npos) return "";
    size_t q2 = s.find('"', q1 + 1);
    if (q2 == std::string::npos || q2 <= q1 + 1) return "";
    return s.substr(q1 + 1, q2 - q1 - 1);
}

bool CatalogManager::loadFromJsonString(const std::string& jsonStr, std::string& outError) {
    if (jsonStr.empty()) {
        outError = "Получен пустой ответ от сервера";
        return false;
    }

    size_t startPos = 0;
    if (jsonStr.size() >= 3 &&
        static_cast<unsigned char>(jsonStr[0]) == 0xEF &&
        static_cast<unsigned char>(jsonStr[1]) == 0xBB &&
        static_cast<unsigned char>(jsonStr[2]) == 0xBF) {
        startPos = 3;
    }

    while (startPos < jsonStr.size() &&
           (jsonStr[startPos] == ' ' || jsonStr[startPos] == '\t' ||
            jsonStr[startPos] == '\r' || jsonStr[startPos] == '\n')) {
        startPos++;
    }

    if (startPos >= jsonStr.size()) {
        outError = "Получен пустой документ";
        return false;
    }

    if (jsonStr[startPos] == '<') {
        outError = "Сервер вернул HTML-страницу (блокировка сети или авторизация Wi-Fi)";
        return false;
    }

    try {
        json root = json::parse(startPos == 0 ? jsonStr : jsonStr.substr(startPos));

        if (!root.is_object()) {
            outError = "Root must be a JSON object";
            return false;
        }

        if (!root.contains("schemaVersion") || !root["schemaVersion"].is_number_integer()) {
            outError = "Missing or invalid schemaVersion";
            return false;
        }

        int schemaVer = root["schemaVersion"].get<int>();
        if (schemaVer != 1) {
            outError = "Unsupported schema version: " + std::to_string(schemaVer) + ", expected 1";
            return false;
        }

        m_schemaVersion = schemaVer;
        m_updatedAt = safeStr(root, "updatedAt", "");

        if (!root.contains("games") || !root["games"].is_array()) {
            outError = "'games' array missing in catalog";
            return false;
        }

        std::vector<GameCatalogEntry> parsedGames;
        parsedGames.reserve(root["games"].size());
        std::unordered_map<std::string, size_t> parsedIndex;
        parsedIndex.reserve(root["games"].size());
        size_t totalVars = 0;
        size_t hevcVars = 0;

        for (const auto& jGame : root["games"]) {
            if (!jGame.is_object()) continue;

            std::string rawTitleId = safeStr(jGame, "titleId", "");
            if (!Config::isValidTitleId(rawTitleId)) {
                continue;
            }

            std::string normTitleId = Config::normalizeTitleId(rawTitleId);
            if (parsedIndex.find(normTitleId) != parsedIndex.end()) {
                continue;
            }

            GameCatalogEntry entry;
            entry.titleId = normTitleId;
            entry.title = safeStr(jGame, "title", "Unknown Title");
            entry.publisher = safeStr(jGame, "publisher", "");
            entry.iconUrl = safeStr(jGame, "iconUrl", "");

            if (jGame.contains("variants") && jGame["variants"].is_array()) {
                entry.variants.reserve(jGame["variants"].size());
                for (const auto& jVar : jGame["variants"]) {
                    if (!jVar.is_object()) continue;

                    Variant v;
                    v.id = safeStr(jVar, "id", "");
                    v.name = safeStr(jVar, "name", "Standard");
                    v.style = stringToStyle(safeStr(jVar, "style", ""));
                    v.version = safeStr(jVar, "version", "1.0");
                    v.url = safeStr(jVar, "url", "");
                    v.previewUrl = safeStr(jVar, "previewUrl", "");
                    v.sizeBytes = safeU64(jVar, "sizeBytes", 0);
                    v.sha256 = safeStr(jVar, "sha256", "");
                    v.durationSec = safeDouble(jVar, "durationSec", 0.0);
                    v.author = safeStr(jVar, "author", "Community");
                    v.codec = safeStr(jVar, "codec", "h264");
                    v.width = safeInt(jVar, "width", 1280);
                    v.height = safeInt(jVar, "height", 720);
                    v.fps = safeDouble(jVar, "fps", 30.0);
                    v.hasAudio = safeBool(jVar, "hasAudio", false);
                    v.notes = safeStr(jVar, "notes", "");

                    v.hasIcon = safeBool(jVar, "hasIcon", false);
                    v.iconUrl = safeStr(jVar, "iconUrl", "");
                    v.iconSizeBytes = safeU64(jVar, "iconSizeBytes", 0);
                    v.iconCodec = safeStr(jVar, "iconCodec", "hevc");
                    v.iconWidth = safeInt(jVar, "iconWidth", 256);
                    v.iconHeight = safeInt(jVar, "iconHeight", 256);
                    if (!v.iconUrl.empty()) {
                        v.hasIcon = true;
                    }

                    // Пропускаем отдельный битый/небезопасный вариант, а не роняем весь каталог
                    if (!v.url.empty() && v.url.rfind("https://", 0) != 0) {
                        continue;
                    }
                    if (!v.iconUrl.empty() && v.iconUrl.rfind("https://", 0) != 0) {
                        v.iconUrl.clear();
                        v.hasIcon = false;
                    }

                    if (v.codec == "hevc" || v.codec == "h265") {
                        hevcVars++;
                    }
                    totalVars++;
                    entry.variants.push_back(std::move(v));
                }
            }

            parsedIndex[normTitleId] = parsedGames.size();
            parsedGames.push_back(std::move(entry));
        }

        if (parsedGames.empty()) {
            outError = "Каталог не содержит валидных записей игр";
            return false;
        }
        m_games = std::move(parsedGames);
        m_titleIdIndex = std::move(parsedIndex);
        m_totalVariantsCount = totalVars;
        m_hevcVariantsCount = hevcVars;
        return true;
    } catch (const std::exception& ex) {
        std::string snippet = jsonStr.substr(0, std::min<size_t>(jsonStr.size(), 80));
        outError = std::string("Ошибка парсинга JSON: ") + ex.what() + " [Начало ответа: " + snippet + "]";
        return false;
    }
}

bool CatalogManager::loadFromFile(const std::string& filePath, std::string& outError) {
    std::ifstream file(filePath, std::ios::binary | std::ios::ate);
    if (!file.is_open()) {
        outError = "Could not open catalog file: " + filePath;
        return false;
    }

    std::streamsize sz = file.tellg();
    if (sz <= 0 || sz > 32 * 1024 * 1024) {
        outError = "Invalid catalog file size: " + filePath;
        return false;
    }
    file.seekg(0, std::ios::beg);
    std::string content(static_cast<size_t>(sz), '\0');
    if (!file.read(content.data(), sz)) {
        outError = "Failed reading catalog file: " + filePath;
        return false;
    }
    file.close();
    return loadFromJsonString(content, outError);
}

bool CatalogManager::saveRawJsonToCacheFile(const std::string& cacheFilePath, const std::string& rawJson) {
    if (rawJson.empty()) return false;
    std::error_code ec;
    std::filesystem::create_directories(std::filesystem::path(cacheFilePath).parent_path(), ec);
    std::string tmpPath = cacheFilePath + ".tmp";
    {
        std::ofstream file(tmpPath, std::ios::binary | std::ios::trunc);
        if (!file.is_open()) return false;
        file.write(rawJson.data(), static_cast<std::streamsize>(rawJson.size()));
        if (!file.good()) return false;
    }
    // На Switch FatFs rename поверх существующего файла даёт EEXIST — удаляем цель сначала
    std::remove(cacheFilePath.c_str());
    if (std::rename(tmpPath.c_str(), cacheFilePath.c_str()) != 0) {
        std::remove(tmpPath.c_str());
        return false;
    }
    return true;
}

const GameCatalogEntry* CatalogManager::findByTitleId(const std::string& titleId) const {
    std::string norm = Config::normalizeTitleId(titleId);
    auto it = m_titleIdIndex.find(norm);
    if (it != m_titleIdIndex.end()) {
        return &m_games[it->second];
    }
    return nullptr;
}

std::vector<GameCatalogEntry> CatalogManager::searchByTitle(const std::string& keyword) const {
    std::vector<GameCatalogEntry> results;
    if (keyword.empty()) {
        return m_games;
    }

    std::string lowerKey = toLowerString(keyword);
    for (const auto& game : m_games) {
        std::string lowerTitle = toLowerString(game.title);
        std::string lowerTid = toLowerString(game.titleId);
        if (lowerTitle.find(lowerKey) != std::string::npos || lowerTid.find(lowerKey) != std::string::npos) {
            results.push_back(game);
        }
    }
    return results;
}

std::vector<GameCatalogEntry> CatalogManager::filterByStyle(CoverStyle style) const {
    if (style == CoverStyle::Unknown) {
        return m_games;
    }

    std::vector<GameCatalogEntry> results;
    for (const auto& game : m_games) {
        GameCatalogEntry filtered = game;
        filtered.variants.clear();
        for (const auto& v : game.variants) {
            if (v.style == style) {
                filtered.variants.push_back(v);
            }
        }
        if (!filtered.variants.empty()) {
            results.push_back(filtered);
        }
    }
    return results;
}

void CatalogManager::matchInstalledTitles(std::vector<InstalledTitle>& installedTitles) const {
    for (auto& installed : installedTitles) {
        const auto* match = findByTitleId(installed.titleId);
        if (match) {
            installed.hasCatalogMatch = true;
            installed.catalogEntry = *match;
            if (installed.name.empty() || installed.name == "Unknown Game") {
                installed.name = match->title;
            }
            if (installed.author.empty() || installed.author == "Unknown Publisher") {
                installed.author = match->publisher;
            }
        } else {
            installed.hasCatalogMatch = false;
        }
    }
}

} // namespace h3h
