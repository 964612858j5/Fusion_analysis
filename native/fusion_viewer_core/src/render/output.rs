//! What leaves the composition: `final` blitted to Qt's framebuffer, and
//! read back for tests.

use super::{Clip, Render};
use glow::HasContext;

impl Render {
    /// Spike: draw this session's cached image through its clip on the shared
    /// destination. The destination must have a stencil attachment.
    pub unsafe fn blit_region(&mut self, gl: &glow::Context, fbo: u32, w: i32, h: i32,
                              shown: bool, view: [f32; 4], clip: &Clip) -> Result<(), String> {
        let source = if shown { self.labels.as_ref().and_then(|l| l.shown.as_ref()).map(|t| t.tex) }
                     else { None }.or_else(|| self.fin.as_ref().map(|t| t.tex));
        let Some(source) = source else { return Ok(()) };
        unsafe {
            let mut scissor = [0; 4];
            gl.get_parameter_i32_slice(glow::SCISSOR_BOX, &mut scissor);
            gl.bind_framebuffer(glow::FRAMEBUFFER, std::num::NonZeroU32::new(fbo).map(glow::NativeFramebuffer));
            if clip.polygon.is_some() {
                let attachment = if fbo == 0 { glow::STENCIL } else { glow::STENCIL_ATTACHMENT };
                let kind = gl.get_framebuffer_attachment_parameter_i32(glow::FRAMEBUFFER, attachment, glow::FRAMEBUFFER_ATTACHMENT_OBJECT_TYPE);
                if kind == glow::NONE as i32 || gl.get_framebuffer_attachment_parameter_i32(glow::FRAMEBUFFER, attachment, glow::FRAMEBUFFER_ATTACHMENT_STENCIL_SIZE) < 1 {
                    return Err("shared framebuffer needs a stencil attachment".into());
                }
            }
            gl.viewport(0, 0, w, h);
            gl.disable(glow::SCISSOR_TEST);
            gl.disable(glow::STENCIL_TEST);
            gl.stencil_mask(0xff);
            gl.clear_stencil(0);
            gl.clear(glow::STENCIL_BUFFER_BIT);
            if clip.scissor.is_some_and(|s| s[2] <= 0 || s[3] <= 0) {
                crate::stencil::restore(gl, scissor);
                return Ok(());
            }
            if let Some(points) = &clip.polygon {
                crate::stencil::write_polygon(gl, self.progs.mask, self.progs.mask_vao, self.progs.mask_vbo, points, view);
            }
            if let Some(s) = clip.scissor {
                gl.enable(glow::SCISSOR_TEST);
                gl.scissor(s[0], s[1], s[2].max(0), s[3].max(0));
            }
            gl.disable(glow::BLEND);
            let p = self.progs.final_overlay;
            gl.use_program(Some(p));
            gl.active_texture(glow::TEXTURE0);
            gl.bind_texture(glow::TEXTURE_2D, Some(source));
            let l = self.uloc(gl, p, "u_input");
            gl.uniform_1_i32(l.as_ref(), 0);
            gl.bind_vertex_array(Some(self.vao));
            gl.draw_arrays(glow::TRIANGLES, 0, 3);
            gl.bind_vertex_array(None);
            gl.bind_texture(glow::TEXTURE_2D, None);
            gl.use_program(None);
            crate::stencil::restore(gl, scissor);
        }
        Ok(())
    }
    /// `final` -- or `shown` when masks were drawn over it -- to Qt's
    /// framebuffer at device size (NEAREST), leaving the draw and read
    /// framebuffers bound to `fbo`.
    pub unsafe fn blit(&self, gl: &glow::Context, fbo: u32, w: i32, h: i32, shown: bool) {
        let Some(source) = self.presented(shown) else { return };
        let target = std::num::NonZeroU32::new(fbo).map(glow::NativeFramebuffer);
        unsafe {
            gl.bind_framebuffer(glow::READ_FRAMEBUFFER, Some(source));
            gl.bind_framebuffer(glow::DRAW_FRAMEBUFFER, target);
            gl.blit_framebuffer(0, 0, self.size.0, self.size.1, 0, 0, w, h,
                                glow::COLOR_BUFFER_BIT, glow::NEAREST);
            gl.bind_framebuffer(glow::FRAMEBUFFER, target);
        }
    }

    /// `final` (or with `shown`, what is presented) as RGBA8 rows, top row
    /// first (`readback_rgba_for_test` / `readback_shown_for_test`).
    pub unsafe fn readback(&self, gl: &glow::Context, shown: bool) -> Vec<u8> {
        let Some(source) = self.presented(shown) else { return Vec::new() };
        let (w, h) = (self.size.0 as usize, self.size.1 as usize);
        let mut px = vec![0u8; w * h * 4];
        unsafe {
            gl.bind_framebuffer(glow::READ_FRAMEBUFFER, Some(source));
            gl.pixel_store_i32(glow::PACK_ALIGNMENT, 1);
            gl.read_pixels(0, 0, w as i32, h as i32, glow::RGBA, glow::UNSIGNED_BYTE,
                           glow::PixelPackData::Slice(Some(&mut px)));
            gl.pixel_store_i32(glow::PACK_ALIGNMENT, 4);
            gl.bind_framebuffer(glow::READ_FRAMEBUFFER, None);
        }
        let mut out = vec![0u8; px.len()];
        for y in 0..h {
            out[y * w * 4..(y + 1) * w * 4].copy_from_slice(&px[(h - 1 - y) * w * 4..(h - y) * w * 4]);
        }
        out
    }

    /// The screen id image of the last layer drawn, rows top first.
    pub unsafe fn readback_ids(&self, gl: &glow::Context) -> Vec<u32> {
        let Some(t) = self.labels.as_ref().and_then(|l| l.ids.as_ref()) else { return Vec::new() };
        let (w, h) = (self.size.0 as usize, self.size.1 as usize);
        let mut px = vec![0u32; w * h];
        unsafe {
            gl.bind_framebuffer(glow::READ_FRAMEBUFFER, Some(t.fbo));
            gl.pixel_store_i32(glow::PACK_ALIGNMENT, 1);
            let bytes = std::slice::from_raw_parts_mut(px.as_mut_ptr() as *mut u8, w * h * 4);
            gl.read_pixels(0, 0, w as i32, h as i32, glow::RED_INTEGER, glow::UNSIGNED_INT,
                           glow::PixelPackData::Slice(Some(bytes)));
            gl.pixel_store_i32(glow::PACK_ALIGNMENT, 4);
            gl.bind_framebuffer(glow::READ_FRAMEBUFFER, None);
        }
        let mut out = vec![0u32; px.len()];
        for y in 0..h {
            out[y * w..(y + 1) * w].copy_from_slice(&px[(h - 1 - y) * w..(h - y) * w]);
        }
        out
    }

    /// The target `paintGL` puts on screen: `shown` when masks were drawn.
    pub fn presented(&self, shown: bool) -> Option<glow::Framebuffer> {
        if shown {
            if let Some(t) = self.labels.as_ref().and_then(|l| l.shown.as_ref()) {
                return Some(t.fbo);
            }
        }
        self.fin.as_ref().map(|t| t.fbo)
    }
}
