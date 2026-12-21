#pragma once

#include "core/types.hpp"
#include <string>
#include <vector>
#include <unordered_map>
#include <memory>

namespace h3h {

class CatalogManager {
public:
    CatalogManager();

    // Load and parse catalog from raw JSON string
    bool loadFromJsonString(const std::string& jsonStr, std::string& outError);

    // Load from local file (cache or fixture)
    bool loadFromFile(const std::string& filePath, std::string& outError);

    // Быстрое чтение поля updatedAt из первых 512 байт файла без парсинга всего JSON
    static std::string peekUpdatedAt(const std::string& filePath);

    // Прямое сохранение сырого JSON в кэш без удержания m_rawJson в RAM
    static bool saveRawJsonToCacheFile(const std::string& cacheFilePath, const std::string& rawJson);

    // Очистка данных в памяти
    void clear();

    // Queries
    size_t getGamesCount() const { return m_games.size(); }
    size_t getTotalVariantsCount() const { return m_totalVariantsCount; }
    size_t getHevcVariantsCount() const { return m_hevcVariantsCount; }
    int getSchemaVersion() const { return m_schemaVersion; }
    const std::string& getUpdatedAt() const { return m_updatedAt; }

    const std::vector<GameCatalogEntry>& getAllGames() const { return m_games; }

    // Find game by Title ID (strictly case-insensitive)
    const GameCatalogEntry* findByTitleId(const std::string& titleId) const;

    // Нормализация названия игры для авто-матчинга форвардеров (PS Vita / PSP / Xbox 360 / региональных версий)
    static std::string normalizeTitleForMatch(const std::string& rawTitle, bool stripEditionWords = false);

    // Поиск игры по нормализованному названию (O(1) через предвычисленные индексы)
    const GameCatalogEntry* findByTitleName(const std::string& rawTitle) const;

    // Search games by title keyword (case-insensitive substring)
    std::vector<GameCatalogEntry> searchByTitle(const std::string& keyword) const;

    // Filter by visual style
    std::vector<GameCatalogEntry> filterByStyle(CoverStyle style) const;

    // Match a list of installed titles against this catalog
    void matchInstalledTitles(std::vector<InstalledTitle>& installedTitles) const;

private:
    int m_schemaVersion{1};
    std::string m_updatedAt;
    std::vector<GameCatalogEntry> m_games;
    std::unordered_map<std::string, size_t> m_titleIdIndex;       // Normalized uppercase -> index in m_games
    std::unordered_map<std::string, size_t> m_exactNormTitleIndex; // Нормализованное название -> index in m_games
    std::unordered_map<std::string, size_t> m_coreNormTitleIndex;  // Очищенное ядро названия -> index in m_games
    size_t m_totalVariantsCount{0};
    size_t m_hevcVariantsCount{0};
};

} // namespace h3h
