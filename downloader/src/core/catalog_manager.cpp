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

// Lowercase ASCII + базовая кириллица UTF-8 (А-Я, Ё -> а-я, е)
std::string toLowerUtf8Basic(const std::string& s) {
    std::string out;
    out.reserve(s.size());
    for (size_t i = 0; i < s.size(); ) {
        unsigned char c = static_cast<unsigned char>(s[i]);
        if (c < 0x80) {
            out.push_back(static_cast<char>(std::tolower(c)));
            i += 1;
        } else if (c == 0xD0 && i + 1 < s.size()) {
            unsigned char c2 = static_cast<unsigned char>(s[i + 1]);
            if (c2 == 0x81) {
                // Ё -> е (0xD0 0xB5)
                out.push_back(static_cast<char>(0xD0));
                out.push_back(static_cast<char>(0xB5));
            } else if (c2 >= 0x90 && c2 <= 0x9F) {
                // А-П -> а-п (0xD0 0xB0..0xBF)
                out.push_back(static_cast<char>(0xD0));
                out.push_back(static_cast<char>(c2 + 0x20));
            } else if (c2 >= 0xA0 && c2 <= 0xAF) {
                // Р-Я -> р-я (0xD1 0x80..0x8F)
                out.push_back(static_cast<char>(0xD1));
                out.push_back(static_cast<char>(c2 - 0x20));
            } else {
                out.push_back(s[i]);
                out.push_back(s[i + 1]);
            }
            i += 2;
        } else if (c == 0xD1 && i + 1 < s.size() && static_cast<unsigned char>(s[i + 1]) == 0x91) {
            // ё -> е
            out.push_back(static_cast<char>(0xD0));
            out.push_back(static_cast<char>(0xB5));
            i += 2;
        } else {
            out.push_back(s[i]);
            i += 1;
        }
    }
    return out;
}

bool isFourDigitYear(const std::string& s) {
    if (s.size() != 4) return false;
    for (char c : s) {
        if (!std::isdigit(static_cast<unsigned char>(c))) return false;
    }
    int yr = (s[0] - '0') * 1000 + (s[1] - '0') * 100 + (s[2] - '0') * 10 + (s[3] - '0');
    return yr >= 1980 && yr <= 2035;
}

bool isForwarderNoiseToken(const std::string& tok) {
    static const char* const kNoise[] = {
        "psvita", "psp", "xbox360", "x360", "ppsspp", "retroarch",
        "vita2hos", "xenonrecomp", "recompiled", "recomp", "forwarder",
        "nsp", "nsz", "xci", "repack", "homebrew", "vpk", "iso", "cso"
    };
    for (const char* w : kNoise) {
        if (tok == w) return true;
    }
    return false;
}

bool isEditionSuffixToken(const std::string& tok) {
    static const char* const kEditions[] = {
        "the", "edition", "complete", "definitive", "remastered",
        "hd", "deluxe", "goty", "special", "ultimate", "enhanced",
        "directors", "cut", "port", "usa", "eur", "jpn", "rus", "eng"
    };
    for (const char* w : kEditions) {
        if (tok == w) return true;
    }
    return false;
}

std::string mapRomanToken(const std::string& tok) {
    if (tok == "ii") return "2";
    if (tok == "iii") return "3";
    if (tok == "iv") return "4";
    if (tok == "vi") return "6";
    if (tok == "vii") return "7";
    if (tok == "viii") return "8";
    if (tok == "ix") return "9";
    if (tok == "xi") return "11";
    if (tok == "xii") return "12";
    if (tok == "xiii") return "13";
    if (tok == "xiv") return "14";
    if (tok == "xv") return "15";
    if (tok == "xvi") return "16";
    return tok;
}

int scoreCatalogEntryForTitleIndex(const GameCatalogEntry& g) {
    int score = static_cast<int>(g.variants.size()) * 10;
    bool hasHevc = false;
    bool hasIcon = false;
    for (const auto& v : g.variants) {
        if (v.codec == "hevc" || v.codec == "h265") hasHevc = true;
        if (v.hasIcon || !v.iconUrl.empty()) hasIcon = true;
    }
    if (hasHevc) score += 8;
    if (hasIcon) score += 8;
    if (!Config::isVirtualPlatformTitleId(g.titleId)) score += 2;
    return score;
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
    m_exactNormTitleIndex.clear();
    m_coreNormTitleIndex.clear();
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

        // Строим быстрые O(1) индексы нормализованных названий для авто-матчинга портов и региональных версий
        std::unordered_map<std::string, size_t> exactNormIdx;
        std::unordered_map<std::string, size_t> coreNormIdx;
        exactNormIdx.reserve(parsedGames.size() * 2);
        coreNormIdx.reserve(parsedGames.size() * 2);

        auto registerTitleKey = [&](const std::string& candidateTitle, size_t gameIdx) {
            if (candidateTitle.empty()) return;
            int candScore = scoreCatalogEntryForTitleIndex(parsedGames[gameIdx]);

            std::string exactKey = normalizeTitleForMatch(candidateTitle, false);
            if (exactKey.size() >= 3) {
                auto it = exactNormIdx.find(exactKey);
                if (it == exactNormIdx.end() ||
                    candScore > scoreCatalogEntryForTitleIndex(parsedGames[it->second])) {
                    exactNormIdx[exactKey] = gameIdx;
                }
            }

            std::string coreKey = normalizeTitleForMatch(candidateTitle, true);
            if (coreKey.size() >= 3) {
                auto it = coreNormIdx.find(coreKey);
                if (it == coreNormIdx.end() ||
                    candScore > scoreCatalogEntryForTitleIndex(parsedGames[it->second])) {
                    coreNormIdx[coreKey] = gameIdx;
                }
            }
        };

        for (size_t i = 0; i < parsedGames.size(); ++i) {
            const std::string& title = parsedGames[i].title;
            registerTitleKey(title, i);

            // Поддержка двуязычных названий через " / " (например "Ведьмак 3 / The Witcher 3")
            size_t slashPos = title.find(" / ");
            if (slashPos != std::string::npos) {
                registerTitleKey(title.substr(0, slashPos), i);
                registerTitleKey(title.substr(slashPos + 3), i);
            }

            // Поддержка локализованного названия в скобках (например "Hogwarts Legacy (Хогвартс. Наследие)")
            size_t lp = title.find('(');
            size_t rp = (lp != std::string::npos) ? title.find(')', lp + 1) : std::string::npos;
            if (lp != std::string::npos && rp != std::string::npos && rp > lp + 4) {
                std::string inside = title.substr(lp + 1, rp - lp - 1);
                if (!isFourDigitYear(inside)) {
                    std::string insideNorm = normalizeTitleForMatch(inside, false);
                    if (insideNorm.size() >= 4) {
                        registerTitleKey(inside, i);
                    }
                }
            }
        }

        m_games = std::move(parsedGames);
        m_titleIdIndex = std::move(parsedIndex);
        m_exactNormTitleIndex = std::move(exactNormIdx);
        m_coreNormTitleIndex = std::move(coreNormIdx);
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

std::string CatalogManager::normalizeTitleForMatch(const std::string& rawTitle, bool stripEditionWords) {
    if (rawTitle.empty()) return "";

    // 1. Обрезаем хвост после " + " (DLC / бонусы в описаниях)
    std::string work = rawTitle;
    size_t plusPos = work.find(" + ");
    if (plusPos != std::string::npos && plusPos >= 3) {
        work = work.substr(0, plusPos);
    }

    // 2. Вычищаем UTF-8 знаки товарных марок, типографские тире и апострофы
    std::string cleaned;
    cleaned.reserve(work.size());
    for (size_t i = 0; i < work.size(); ) {
        unsigned char c = static_cast<unsigned char>(work[i]);
        // ™ (E2 84 A2)
        if (c == 0xE2 && i + 2 < work.size() &&
            static_cast<unsigned char>(work[i + 1]) == 0x84 &&
            static_cast<unsigned char>(work[i + 2]) == 0xA2) {
            i += 3;
            continue;
        }
        // — (E2 80 94), – (E2 80 93) -> пробел
        if (c == 0xE2 && i + 2 < work.size() &&
            static_cast<unsigned char>(work[i + 1]) == 0x80 &&
            (static_cast<unsigned char>(work[i + 2]) == 0x93 || static_cast<unsigned char>(work[i + 2]) == 0x94)) {
            cleaned.push_back(' ');
            i += 3;
            continue;
        }
        // ’ (E2 80 99), ‘ (E2 80 98) -> склеиваем (Assassin’s -> Assassins)
        if (c == 0xE2 && i + 2 < work.size() &&
            static_cast<unsigned char>(work[i + 1]) == 0x80 &&
            (static_cast<unsigned char>(work[i + 2]) == 0x98 || static_cast<unsigned char>(work[i + 2]) == 0x99)) {
            i += 3;
            continue;
        }
        // ® (C2 AE), © (C2 A9)
        if (c == 0xC2 && i + 1 < work.size() &&
            (static_cast<unsigned char>(work[i + 1]) == 0xAE || static_cast<unsigned char>(work[i + 1]) == 0xA9)) {
            i += 2;
            continue;
        }
        if (c == '\'') {
            i += 1;
            continue;
        }
        if (c == '&') {
            cleaned.append(" and ");
            i += 1;
            continue;
        }
        cleaned.push_back(work[i]);
        i += 1;
    }

    // 3. Вырезаем теги в квадратных [...] и круглых (...) скобках (сохраняя 4-значный год релиза)
    std::string noBrackets;
    noBrackets.reserve(cleaned.size());
    for (size_t i = 0; i < cleaned.size(); ) {
        if (cleaned[i] == '[') {
            size_t end = cleaned.find(']', i + 1);
            if (end != std::string::npos) {
                noBrackets.push_back(' ');
                i = end + 1;
                continue;
            }
        } else if (cleaned[i] == '(') {
            size_t end = cleaned.find(')', i + 1);
            if (end != std::string::npos) {
                std::string inside = cleaned.substr(i + 1, end - i - 1);
                // Обрезаем пробелы внутри скобок
                size_t a = 0;
                while (a < inside.size() && std::isspace(static_cast<unsigned char>(inside[a]))) ++a;
                size_t b = inside.size();
                while (b > a && std::isspace(static_cast<unsigned char>(inside[b - 1]))) --b;
                std::string trimmed = inside.substr(a, b - a);
                if (isFourDigitYear(trimmed)) {
                    noBrackets.push_back(' ');
                    noBrackets.append(trimmed);
                    noBrackets.push_back(' ');
                } else {
                    noBrackets.push_back(' ');
                }
                i = end + 1;
                continue;
            }
        }
        noBrackets.push_back(cleaned[i]);
        i += 1;
    }

    // 4. Lowercase (ASCII + кириллица) и токенизация
    std::string lowered = toLowerUtf8Basic(noBrackets);
    std::vector<std::string> rawTokens;
    std::string cur;
    for (size_t i = 0; i < lowered.size(); ++i) {
        unsigned char c = static_cast<unsigned char>(lowered[i]);
        if (c >= 0x80 || std::isalnum(c)) {
            cur.push_back(lowered[i]);
        } else if (!cur.empty()) {
            rawTokens.push_back(std::move(cur));
            cur.clear();
        }
    }
    if (!cur.empty()) {
        rawTokens.push_back(std::move(cur));
    }

    // 5. Фильтрация тегов форвардеров/платформ + раскрытие аббревиатур + римские цифры
    std::vector<std::string> finalTokens;
    finalTokens.reserve(rawTokens.size() + 3);
    for (size_t i = 0; i < rawTokens.size(); ++i) {
        const std::string& tok = rawTokens[i];
        // Парные названия платформ (ps vita, xbox 360, nintendo switch)
        if (i + 1 < rawTokens.size()) {
            const std::string& nxt = rawTokens[i + 1];
            if ((tok == "ps" && nxt == "vita") ||
                (tok == "xbox" && nxt == "360") ||
                (tok == "nintendo" && nxt == "switch")) {
                ++i;
                continue;
            }
        }
        if (isForwarderNoiseToken(tok)) {
            continue;
        }
        if (stripEditionWords && isEditionSuffixToken(tok)) {
            continue;
        }
        if (tok == "gta") {
            finalTokens.push_back("grand");
            finalTokens.push_back("theft");
            finalTokens.push_back("auto");
            continue;
        }
        if (tok == "mgs") {
            finalTokens.push_back("metal");
            finalTokens.push_back("gear");
            finalTokens.push_back("solid");
            continue;
        }
        if (tok == "gow") {
            finalTokens.push_back("god");
            finalTokens.push_back("of");
            finalTokens.push_back("war");
            continue;
        }
        if (tok == "nfs") {
            finalTokens.push_back("need");
            finalTokens.push_back("for");
            finalTokens.push_back("speed");
            continue;
        }
        finalTokens.push_back(mapRomanToken(tok));
    }

    std::string result;
    for (size_t i = 0; i < finalTokens.size(); ++i) {
        if (i > 0) result.push_back(' ');
        result.append(finalTokens[i]);
    }
    return result;
}

const GameCatalogEntry* CatalogManager::findByTitleName(const std::string& rawTitle) const {
    if (rawTitle.empty() || rawTitle == "Unknown Game") {
        return nullptr;
    }

    auto lookupSingle = [&](const std::string& titlePart) -> const GameCatalogEntry* {
        std::string exactKey = normalizeTitleForMatch(titlePart, false);
        if (exactKey.size() >= 3) {
            auto it = m_exactNormTitleIndex.find(exactKey);
            if (it != m_exactNormTitleIndex.end()) {
                return &m_games[it->second];
            }
        }
        std::string coreKey = normalizeTitleForMatch(titlePart, true);
        if (coreKey.size() >= 3) {
            auto it = m_coreNormTitleIndex.find(coreKey);
            if (it != m_coreNormTitleIndex.end()) {
                return &m_games[it->second];
            }
        }
        return nullptr;
    };

    if (const auto* hit = lookupSingle(rawTitle)) {
        return hit;
    }

    // Если в NACP двуязычное название через " / ", пробуем обе части
    size_t slashPos = rawTitle.find(" / ");
    if (slashPos != std::string::npos) {
        if (const auto* hit = lookupSingle(rawTitle.substr(0, slashPos))) {
            return hit;
        }
        if (const auto* hit = lookupSingle(rawTitle.substr(slashPos + 3))) {
            return hit;
        }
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
        installed.matchedByTitle = false;
        const auto* match = findByTitleId(installed.titleId);

        // Если строгого совпадения по Title ID нет (форвардеры PS Vita / PSP / Xbox 360,
        // репаки или другой регион Switch) либо запись пустая — ищем автоматически по названию NACP
        if (!match || match->variants.empty()) {
            const auto* nameMatch = findByTitleName(installed.name);
            if (nameMatch && !nameMatch->variants.empty()) {
                match = nameMatch;
                installed.matchedByTitle = true;
            }
        }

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
