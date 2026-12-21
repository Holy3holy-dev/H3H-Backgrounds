#pragma once

#include <string>
#include <cstdint>
#include <cstdio>

#ifdef HAS_SDL2
#include <SDL2/SDL.h>

extern "C" {
#include <libavcodec/avcodec.h>
#include <libavformat/avformat.h>
#include <libavformat/avio.h>
#include <libswscale/swscale.h>
#include <libavutil/imgutils.h>
#include <libavutil/time.h>
}

namespace h3h {
namespace ui {

class VideoPlayer {
public:
    VideoPlayer();
    ~VideoPlayer();

    VideoPlayer(const VideoPlayer&) = delete;
    VideoPlayer& operator=(const VideoPlayer&) = delete;

    bool open(const std::string& filepath, SDL_Renderer* renderer);
    void close();
    void update();
    void render(SDL_Renderer* renderer, const SDL_Rect* dstRect = nullptr);

    bool isPlaying() const { return m_isOpen && m_hasDecodedFirstFrame; }
    int getWidth() const { return m_width; }
    int getHeight() const { return m_height; }
    double getFps() const { return m_fps; }
    int getDecodedFrames() const { return m_decodedFrames; }
    const std::string& getFilePath() const { return m_filepath; }

private:
    bool uploadDecodedFrame();

    std::string m_filepath;
    bool m_isOpen{false};
    bool m_hasDecodedFirstFrame{false};
    int m_decodedFrames{0};
    int m_width{0};
    int m_height{0};
    int m_targetWidth{1280};
    int m_targetHeight{720};
    int m_swsSrcWidth{0};
    int m_swsSrcHeight{0};
    AVPixelFormat m_swsSrcFmt{AV_PIX_FMT_NONE};
    double m_fps{30.0};
    int64_t m_frameIntervalMs{33};
    uint32_t m_lastFrameTime{0};

    FILE* m_fileHandle{nullptr};
    uint8_t* m_avioBuffer{nullptr};
    AVIOContext* m_avioCtx{nullptr};

    AVFormatContext* m_formatCtx{nullptr};
    AVCodecContext* m_codecCtx{nullptr};
    SwsContext* m_swsCtx{nullptr};
    AVFrame* m_frame{nullptr};
    AVPacket* m_packet{nullptr};
    int m_videoStream{-1};

    SDL_Texture* m_texture{nullptr};
};

} // namespace ui
} // namespace h3h
#endif
