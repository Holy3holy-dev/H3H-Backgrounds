#include "ui/video_player.hpp"
#include <algorithm>
#include <iostream>

#ifdef HAS_SDL2

namespace h3h {
namespace ui {

namespace {

static int avioReadPacket(void* opaque, uint8_t* buf, int buf_size) {
    FILE* f = static_cast<FILE*>(opaque);
    if (!f || !buf || buf_size <= 0) return AVERROR_EOF;
    size_t r = fread(buf, 1, static_cast<size_t>(buf_size), f);
    if (r == 0) {
        if (feof(f)) return AVERROR_EOF;
        return AVERROR(EIO);
    }
    return static_cast<int>(r);
}

static int64_t avioSeekPacket(void* opaque, int64_t offset, int whence) {
    FILE* f = static_cast<FILE*>(opaque);
    if (!f) return -1;

    int cleanWhence = whence & ~0x20000; // Снимаем AVSEEK_FORCE

    if (cleanWhence == AVSEEK_SIZE) {
        long current = ftell(f);
        if (current < 0 || fseek(f, 0, SEEK_END) != 0) return -1;
        long size = ftell(f);
        fseek(f, current, SEEK_SET);
        return static_cast<int64_t>(size);
    }

    int fseek_whence = -1;
    if (cleanWhence == SEEK_CUR) fseek_whence = SEEK_CUR;
    else if (cleanWhence == SEEK_END) fseek_whence = SEEK_END;
    else if (cleanWhence == SEEK_SET) fseek_whence = SEEK_SET;
    else return AVERROR(EINVAL);

    if (fseek(f, static_cast<long>(offset), fseek_whence) != 0) {
        return -1;
    }
    return static_cast<int64_t>(ftell(f));
}

} // anonymous namespace

VideoPlayer::VideoPlayer() {}

VideoPlayer::~VideoPlayer() {
    close();
}

void VideoPlayer::close() {
    if (m_texture) {
        SDL_DestroyTexture(m_texture);
        m_texture = nullptr;
    }
    if (m_frame) {
        av_frame_free(&m_frame);
        m_frame = nullptr;
    }
    if (m_packet) {
        av_packet_free(&m_packet);
        m_packet = nullptr;
    }
    if (m_swsCtx) {
        sws_freeContext(m_swsCtx);
        m_swsCtx = nullptr;
    }
    if (m_codecCtx) {
        avcodec_free_context(&m_codecCtx);
        m_codecCtx = nullptr;
    }
    if (m_formatCtx) {
        avformat_close_input(&m_formatCtx);
        m_formatCtx = nullptr;
    }
    if (m_avioCtx) {
        if (m_avioCtx->buffer) {
            av_freep(&m_avioCtx->buffer);
        }
        avio_context_free(&m_avioCtx);
        m_avioCtx = nullptr;
        m_avioBuffer = nullptr;
    } else if (m_avioBuffer) {
        av_freep(&m_avioBuffer);
        m_avioBuffer = nullptr;
    }
    if (m_fileHandle) {
        fclose(m_fileHandle);
        m_fileHandle = nullptr;
    }

    m_videoStream = -1;
    m_swsSrcWidth = 0;
    m_swsSrcHeight = 0;
    m_swsSrcFmt = AV_PIX_FMT_NONE;
    m_isOpen = false;
    m_hasDecodedFirstFrame = false;
    m_decodedFrames = 0;
    m_filepath.clear();
}

bool VideoPlayer::uploadDecodedFrame() {
    if (!m_frame || !m_texture) return false;

    const int fw = m_frame->width;
    const int fh = m_frame->height;
    const AVPixelFormat fmt = static_cast<AVPixelFormat>(m_frame->format);
    if (fw <= 0 || fh <= 0 || fw > 4096 || fh > 4096 || fmt == AV_PIX_FMT_NONE) {
        av_frame_unref(m_frame);
        return false;
    }

    // Лениво создаём или пересоздаём SwsContext по фактическим параметрам декодированного кадра
    // (устраняет segfault при смене размеров/pix_fmt или нестандартном 10-bit HEVC)
    if (!m_swsCtx || fw != m_swsSrcWidth || fh != m_swsSrcHeight || fmt != m_swsSrcFmt) {
        if (m_swsCtx) {
            sws_freeContext(m_swsCtx);
            m_swsCtx = nullptr;
        }
        m_swsCtx = sws_getContext(
            fw, fh, fmt,
            m_targetWidth, m_targetHeight, AV_PIX_FMT_RGBA,
            SWS_FAST_BILINEAR, nullptr, nullptr, nullptr
        );
        if (!m_swsCtx) {
            av_frame_unref(m_frame);
            return false;
        }
        m_swsSrcWidth = fw;
        m_swsSrcHeight = fh;
        m_swsSrcFmt = fmt;
    }

    bool uploaded = false;
    void* pixels = nullptr;
    int pitch = 0;
    if (SDL_LockTexture(m_texture, nullptr, &pixels, &pitch) == 0 && pixels && pitch > 0) {
        uint8_t* dstData[4] = { static_cast<uint8_t*>(pixels), nullptr, nullptr, nullptr };
        int dstLinesize[4] = { pitch, 0, 0, 0 };
        sws_scale(
            m_swsCtx,
            static_cast<const uint8_t* const*>(m_frame->data),
            m_frame->linesize,
            0, fh,
            dstData, dstLinesize
        );
        SDL_UnlockTexture(m_texture);
        uploaded = true;
        m_hasDecodedFirstFrame = true;
        m_decodedFrames++;
    }

    av_frame_unref(m_frame);
    return uploaded;
}

bool VideoPlayer::open(const std::string& filepath, SDL_Renderer* renderer) {
    close();

    if (!renderer || filepath.empty()) return false;

    m_fileHandle = fopen(filepath.c_str(), "rb");
    if (!m_fileHandle) {
        std::cerr << "[VideoPlayer] Failed to fopen: " << filepath << std::endl;
        return false;
    }
    setvbuf(m_fileHandle, nullptr, _IOFBF, 64 * 1024);

    constexpr size_t AVIO_BUFFER_SIZE = 64 * 1024;
    m_avioBuffer = static_cast<uint8_t*>(av_malloc(AVIO_BUFFER_SIZE));
    if (!m_avioBuffer) {
        close();
        return false;
    }

    m_avioCtx = avio_alloc_context(
        m_avioBuffer,
        AVIO_BUFFER_SIZE,
        0,
        m_fileHandle,
        &avioReadPacket,
        nullptr,
        &avioSeekPacket
    );
    if (!m_avioCtx) {
        close();
        return false;
    }

    m_formatCtx = avformat_alloc_context();
    if (!m_formatCtx) {
        close();
        return false;
    }

    m_formatCtx->pb = m_avioCtx;
    m_formatCtx->flags |= AVFMT_FLAG_CUSTOM_IO | AVFMT_FLAG_NOBUFFER;
    m_formatCtx->probesize = 192 * 1024;
    m_formatCtx->max_analyze_duration = 400000;

    if (avformat_open_input(&m_formatCtx, "", nullptr, nullptr) != 0) {
        std::cerr << "[VideoPlayer] avformat_open_input failed: " << filepath << std::endl;
        close();
        return false;
    }

    if (avformat_find_stream_info(m_formatCtx, nullptr) < 0) {
        std::cerr << "[VideoPlayer] avformat_find_stream_info failed: " << filepath << std::endl;
        close();
        return false;
    }

    m_videoStream = -1;
    for (unsigned int i = 0; i < m_formatCtx->nb_streams; ++i) {
        if (m_formatCtx->streams[i]->codecpar->codec_type == AVMEDIA_TYPE_VIDEO) {
            m_videoStream = static_cast<int>(i);
            break;
        }
    }

    if (m_videoStream == -1) {
        close();
        return false;
    }

    AVCodecParameters* codecPar = m_formatCtx->streams[m_videoStream]->codecpar;
    const AVCodec* codec = avcodec_find_decoder(codecPar->codec_id);
    if (!codec) {
        close();
        return false;
    }

    m_codecCtx = avcodec_alloc_context3(codec);
    if (!m_codecCtx) {
        close();
        return false;
    }

    if (avcodec_parameters_to_context(m_codecCtx, codecPar) < 0) {
        close();
        return false;
    }

    // Экономный режим потоков для стабильной работы в Switch Applet Mode:
    // FF_THREAD_SLICE не держит десятки мегабайт DPB-буферов и не задерживает 1-й кадр на коротких иконках!
    const int codedW = m_codecCtx->width > 0 ? m_codecCtx->width : codecPar->width;
    m_codecCtx->thread_count = (codedW > 0 && codedW <= 512) ? 1 : 2;
    m_codecCtx->thread_type = FF_THREAD_SLICE;

    if (avcodec_open2(m_codecCtx, codec, nullptr) < 0) {
        close();
        return false;
    }

    m_width = m_codecCtx->width;
    m_height = m_codecCtx->height;
    if (m_width <= 0 || m_height <= 0 || m_width > 4096 || m_height > 4096) {
        close();
        return false;
    }

    if (m_width == m_height && m_width > 512) {
        m_targetWidth = 512;
        m_targetHeight = 512;
    } else if (m_width > 1280 || m_height > 720) {
        m_targetWidth = 1280;
        m_targetHeight = 720;
    } else {
        m_targetWidth = m_width;
        m_targetHeight = m_height;
    }

    // Предпочитаем avg_frame_rate, затем r_frame_rate, и строго зажимаем в [5, 60] FPS
    AVStream* st = m_formatCtx->streams[m_videoStream];
    double fps = 30.0;
    if (st->avg_frame_rate.den > 0 && st->avg_frame_rate.num > 0) {
        fps = static_cast<double>(st->avg_frame_rate.num) / static_cast<double>(st->avg_frame_rate.den);
    } else if (st->r_frame_rate.den > 0 && st->r_frame_rate.num > 0) {
        fps = static_cast<double>(st->r_frame_rate.num) / static_cast<double>(st->r_frame_rate.den);
    }
    m_fps = std::clamp(fps, 5.0, 60.0);
    m_frameIntervalMs = std::max<int64_t>(16, static_cast<int64_t>(1000.0 / m_fps));

    m_frame = av_frame_alloc();
    m_packet = av_packet_alloc();
    if (!m_frame || !m_packet) {
        close();
        return false;
    }

    m_texture = SDL_CreateTexture(
        renderer, SDL_PIXELFORMAT_RGBA32,
        SDL_TEXTUREACCESS_STREAMING, m_targetWidth, m_targetHeight
    );
    if (!m_texture) {
        close();
        return false;
    }
    SDL_SetTextureBlendMode(m_texture, SDL_BLENDMODE_NONE);

    m_filepath = filepath;
    m_isOpen = true;
    m_hasDecodedFirstFrame = false;
    m_lastFrameTime = SDL_GetTicks();

    // Декодируем первый кадр (включая flush на EOF для сверхкоротких 1-секундных лупов и иконок)
    int totalPackets = 0;
    int videoPackets = 0;
    while (totalPackets < 300 && videoPackets < 100 && !m_hasDecodedFirstFrame) {
        totalPackets++;
        int ret = av_read_frame(m_formatCtx, m_packet);
        if (ret < 0) {
            // Сливаем буфер декодера перед тем как сдаться
            avcodec_send_packet(m_codecCtx, nullptr);
            while (avcodec_receive_frame(m_codecCtx, m_frame) == 0) {
                if (uploadDecodedFrame()) break;
            }
            if (m_hasDecodedFirstFrame) {
                av_seek_frame(m_formatCtx, m_videoStream, 0, AVSEEK_FLAG_BACKWARD);
                avcodec_flush_buffers(m_codecCtx);
            }
            break;
        }

        if (m_packet->stream_index == m_videoStream) {
            videoPackets++;
            if (avcodec_send_packet(m_codecCtx, m_packet) == 0) {
                while (avcodec_receive_frame(m_codecCtx, m_frame) == 0) {
                    if (uploadDecodedFrame()) break;
                }
            }
        }
        av_packet_unref(m_packet);
    }

    if (!m_hasDecodedFirstFrame) {
        close();
        return false;
    }

    return true;
}

void VideoPlayer::update() {
    if (!m_isOpen || !m_formatCtx || !m_codecCtx) return;

    uint32_t now = SDL_GetTicks();
    if (now - m_lastFrameTime < static_cast<uint32_t>(m_frameIntervalMs)) {
        return;
    }
    m_lastFrameTime += static_cast<uint32_t>(m_frameIntervalMs);
    if (now - m_lastFrameTime > 150) {
        m_lastFrameTime = now;
    }

    bool frameDecoded = false;
    while (avcodec_receive_frame(m_codecCtx, m_frame) == 0) {
        if (uploadDecodedFrame()) {
            frameDecoded = true;
            break;
        }
    }
    if (frameDecoded) return;

    int totalPackets = 0;
    bool loopedOnce = false; // Не более 1 перемотки на кадр (защита от 200x CPU-спина на битом файле)
    while (totalPackets < 120 && !frameDecoded) {
        totalPackets++;
        int ret = av_read_frame(m_formatCtx, m_packet);
        if (ret < 0) {
            if (loopedOnce) {
                // Повторный мгновенный EOF после перемотки -> битый/нечитаемый файл
                close();
                return;
            }
            loopedOnce = true;
            int sret = av_seek_frame(m_formatCtx, m_videoStream, 0, AVSEEK_FLAG_BACKWARD);
            avcodec_flush_buffers(m_codecCtx);
            m_decodedFrames = 0;
            if (sret < 0) {
                break;
            }
            continue;
        }

        if (m_packet->stream_index == m_videoStream) {
            int sret = avcodec_send_packet(m_codecCtx, m_packet);
            if (sret == 0 || sret == AVERROR(EAGAIN)) {
                while (avcodec_receive_frame(m_codecCtx, m_frame) == 0) {
                    if (uploadDecodedFrame()) {
                        frameDecoded = true;
                        break;
                    }
                }
            }
        }
        av_packet_unref(m_packet);
    }
}

void VideoPlayer::render(SDL_Renderer* renderer, const SDL_Rect* dstRect) {
    if (m_isOpen && m_texture && renderer) {
        SDL_Rect fullScreen = {0, 0, 1280, 720};
        const SDL_Rect* r = dstRect ? dstRect : &fullScreen;
        SDL_RenderCopy(renderer, m_texture, nullptr, r);
    }
}

} // namespace ui
} // namespace h3h

#endif
