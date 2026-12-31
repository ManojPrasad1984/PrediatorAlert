package app.watchdog

import android.graphics.SurfaceTexture
import android.opengl.EGL14
import android.opengl.EGLConfig
import android.opengl.GLES11Ext
import android.opengl.GLES20
import android.os.Handler
import android.view.Surface
import app.watchdog.core.RgbaImage
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * Gets pictures out of the phone's video decoder through the graphics chip. Reading the
 * decoder's own format directly fails on some phones; this works on all of them.
 * Create, use and release it on the thread of [handler].
 */
class GlFrameReader(handler: Handler, private val maxWidth: Int, private val due: () -> Boolean, private val onFrame: (RgbaImage) -> Unit) {
    val surface: Surface
    private val texture: SurfaceTexture
    private val display = EGL14.eglGetDisplay(EGL14.EGL_DEFAULT_DISPLAY)
    private val context: android.opengl.EGLContext
    private val pbuffer: android.opengl.EGLSurface
    private val program: Int
    private val videoTexture: Int
    private val target = IntArray(1)
    private val framebuffer = IntArray(1)
    private val matrix = FloatArray(16)
    private var width = 0
    private var height = 0
    private var pixels: ByteBuffer = ByteBuffer.allocateDirect(0)
    private var released = false

    init {
        val v = IntArray(2)
        check(EGL14.eglInitialize(display, v, 0, v, 1)) { "No graphics display" }
        val configs = arrayOfNulls<EGLConfig>(1)
        val attributes = intArrayOf(
            EGL14.EGL_RED_SIZE, 8, EGL14.EGL_GREEN_SIZE, 8, EGL14.EGL_BLUE_SIZE, 8, EGL14.EGL_ALPHA_SIZE, 8,
            EGL14.EGL_RENDERABLE_TYPE, EGL14.EGL_OPENGL_ES2_BIT, EGL14.EGL_SURFACE_TYPE, EGL14.EGL_PBUFFER_BIT, EGL14.EGL_NONE,
        )
        check(EGL14.eglChooseConfig(display, attributes, 0, configs, 0, 1, v, 0) && v[0] > 0) { "No graphics mode" }
        context = EGL14.eglCreateContext(
            display, configs[0], EGL14.EGL_NO_CONTEXT, intArrayOf(EGL14.EGL_CONTEXT_CLIENT_VERSION, 2, EGL14.EGL_NONE), 0,
        )
        pbuffer = EGL14.eglCreatePbufferSurface(
            display, configs[0], intArrayOf(EGL14.EGL_WIDTH, 1, EGL14.EGL_HEIGHT, 1, EGL14.EGL_NONE), 0,
        )
        current()
        program = link()
        val t = IntArray(1)
        GLES20.glGenTextures(1, t, 0)
        videoTexture = t[0]
        GLES20.glBindTexture(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, videoTexture)
        smooth(GLES11Ext.GL_TEXTURE_EXTERNAL_OES)
        texture = SurfaceTexture(videoTexture)
        surface = Surface(texture)
        texture.setOnFrameAvailableListener({ if (!released) next() }, handler)
    }

    fun size(w: Int, h: Int) {
        val scale = minOf(1.0, maxWidth.toDouble() / w)
        val nw = (w * scale).toInt()
        val nh = (h * scale).toInt()
        if (released || nw < 2 || nh < 2 || (nw == width && nh == height)) return
        current()
        GLES20.glDeleteTextures(1, target, 0)
        GLES20.glDeleteFramebuffers(1, framebuffer, 0)
        GLES20.glGenTextures(1, target, 0)
        GLES20.glBindTexture(GLES20.GL_TEXTURE_2D, target[0])
        GLES20.glTexImage2D(GLES20.GL_TEXTURE_2D, 0, GLES20.GL_RGBA, nw, nh, 0, GLES20.GL_RGBA, GLES20.GL_UNSIGNED_BYTE, null)
        smooth(GLES20.GL_TEXTURE_2D)
        GLES20.glGenFramebuffers(1, framebuffer, 0)
        GLES20.glBindFramebuffer(GLES20.GL_FRAMEBUFFER, framebuffer[0])
        GLES20.glFramebufferTexture2D(GLES20.GL_FRAMEBUFFER, GLES20.GL_COLOR_ATTACHMENT0, GLES20.GL_TEXTURE_2D, target[0], 0)
        width = nw
        height = nh
        pixels = ByteBuffer.allocateDirect(nw * nh * 4).order(ByteOrder.nativeOrder())
    }

    private fun next() {
        current()
        texture.updateTexImage() // always, or the decoder stops
        if (width == 0 || !due()) return
        texture.getTransformMatrix(matrix)
        GLES20.glBindFramebuffer(GLES20.GL_FRAMEBUFFER, framebuffer[0])
        GLES20.glViewport(0, 0, width, height)
        GLES20.glUseProgram(program)
        GLES20.glActiveTexture(GLES20.GL_TEXTURE0)
        GLES20.glBindTexture(GLES11Ext.GL_TEXTURE_EXTERNAL_OES, videoTexture)
        GLES20.glUniformMatrix4fv(GLES20.glGetUniformLocation(program, "m"), 1, false, matrix, 0)
        val position = GLES20.glGetAttribLocation(program, "p")
        GLES20.glEnableVertexAttribArray(position)
        GLES20.glVertexAttribPointer(position, 2, GLES20.GL_FLOAT, false, 0, CORNERS)
        GLES20.glDrawArrays(GLES20.GL_TRIANGLE_STRIP, 0, 4)
        pixels.rewind()
        GLES20.glReadPixels(0, 0, width, height, GLES20.GL_RGBA, GLES20.GL_UNSIGNED_BYTE, pixels)
        if (GLES20.glGetError() != GLES20.GL_NO_ERROR) return
        val copy = ByteArray(width * height * 4)
        pixels.rewind()
        pixels.get(copy)
        onFrame(RgbaImage(width, height, copy))
    }

    fun release() {
        if (released) return
        released = true
        surface.release()
        texture.release()
        EGL14.eglMakeCurrent(display, EGL14.EGL_NO_SURFACE, EGL14.EGL_NO_SURFACE, EGL14.EGL_NO_CONTEXT)
        EGL14.eglDestroySurface(display, pbuffer)
        EGL14.eglDestroyContext(display, context) // frees the textures too
        EGL14.eglReleaseThread()
    }

    private fun current() = EGL14.eglMakeCurrent(display, pbuffer, pbuffer, context)

    private fun smooth(kind: Int) {
        GLES20.glTexParameteri(kind, GLES20.GL_TEXTURE_MIN_FILTER, GLES20.GL_LINEAR)
        GLES20.glTexParameteri(kind, GLES20.GL_TEXTURE_MAG_FILTER, GLES20.GL_LINEAR)
        GLES20.glTexParameteri(kind, GLES20.GL_TEXTURE_WRAP_S, GLES20.GL_CLAMP_TO_EDGE)
        GLES20.glTexParameteri(kind, GLES20.GL_TEXTURE_WRAP_T, GLES20.GL_CLAMP_TO_EDGE)
    }

    private fun link(): Int {
        fun shader(type: Int, code: String) = GLES20.glCreateShader(type).also {
            GLES20.glShaderSource(it, code)
            GLES20.glCompileShader(it)
        }
        val id = GLES20.glCreateProgram()
        GLES20.glAttachShader(id, shader(GLES20.GL_VERTEX_SHADER, VERTEX))
        GLES20.glAttachShader(id, shader(GLES20.GL_FRAGMENT_SHADER, FRAGMENT))
        GLES20.glLinkProgram(id)
        val ok = IntArray(1)
        GLES20.glGetProgramiv(id, GLES20.GL_LINK_STATUS, ok, 0)
        check(ok[0] != 0) { "Graphics program: ${GLES20.glGetProgramInfoLog(id)}" }
        return id
    }

    private companion object {
        val CORNERS = ByteBuffer.allocateDirect(32).order(ByteOrder.nativeOrder()).asFloatBuffer().apply {
            put(floatArrayOf(-1f, -1f, 1f, -1f, -1f, 1f, 1f, 1f)).rewind()
        }
        // glReadPixels starts at the bottom row, so the picture is drawn upside down to come out upright.
        const val VERTEX = """
            attribute vec2 p; uniform mat4 m; varying vec2 t;
            void main() { gl_Position = vec4(p, 0.0, 1.0); t = (m * vec4(p.x * 0.5 + 0.5, 0.5 - p.y * 0.5, 0.0, 1.0)).xy; }"""
        const val FRAGMENT = """#extension GL_OES_EGL_image_external : require
            precision mediump float; varying vec2 t; uniform samplerExternalOES s;
            void main() { gl_FragColor = vec4(texture2D(s, t).rgb, 1.0); }"""
    }
}
