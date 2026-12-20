//! The final pass (`Step1GpuLayer._finalize`): the mode's final program
//! from `accum` into `final`, cut to the region rectangle and polygon.

use super::{Clip, Pass, Render};
use glow::HasContext;

// (test function, reference, read mask, write mask, pass operation)
fn region_stencil(polygon: bool, union: bool) -> (u32, i32, u32, u32, u32) {
    (if polygon { glow::EQUAL } else { glow::ALWAYS },
     if polygon { if union { 3 } else { 1 } } else { 2 },
     if polygon { 1 } else { 0xff }, if union { 2 } else { 0 },
     if union { glow::REPLACE } else { glow::KEEP })
}

impl Render {
    /// `_finalize`: with a region, `final` is cleared (colour and stencil)
    /// with no clip, then the polygon stamped and the rectangle set, and
    /// the final pass drawn inside them; a region wholly off screen leaves
    /// the cleared target. Every clip state is restored.
    pub(super) unsafe fn finalize(&mut self, gl: &glow::Context, fin: glow::Framebuffer, input: glow::Texture,
                       view: [f32; 4], fusion: bool, clip: &Clip, pass: Pass) {
        let (w, h) = self.size;
        let clipped = clip.scissor.is_some() || clip.polygon.is_some() || pass != Pass::Legacy;
        let mut scissor_box = [0i32; 4];
        unsafe {
            if clipped {
                gl.get_parameter_i32_slice(glow::SCISSOR_BOX, &mut scissor_box);   // one query, clipped frames only
            }
            gl.bind_framebuffer(glow::FRAMEBUFFER, Some(fin));
            gl.viewport(0, 0, w, h);
            gl.disable(glow::BLEND);
            if clipped && pass == Pass::Legacy {
                gl.disable(glow::SCISSOR_TEST);
                gl.disable(glow::STENCIL_TEST);
                gl.stencil_mask(0xFF);
                gl.clear_color(0.0, 0.0, 0.0, 0.0);
                gl.clear_stencil(0);
                gl.clear(glow::COLOR_BUFFER_BIT | glow::STENCIL_BUFFER_BIT);
                if clip.scissor.is_some_and(|s| s[2] <= 0 || s[3] <= 0) {
                    crate::stencil::restore(gl, scissor_box);
                    return;
                }
                match &clip.polygon {
                    Some(points) => crate::stencil::write_polygon(gl, self.progs.mask, self.progs.mask_vao,
                                                                  self.progs.mask_vbo, points, view),
                    None => gl.stencil_mask(0x00),
                }
                if let Some(s) = clip.scissor {
                    gl.enable(glow::SCISSOR_TEST);
                    gl.scissor(s[0], s[1], s[2], s[3]);
                }
            }
            if pass != Pass::Legacy {
                gl.disable(glow::SCISSOR_TEST);
                if let Some(s) = clip.scissor {
                    if s[2] <= 0 || s[3] <= 0 { crate::stencil::restore(gl, scissor_box); return; }
                    gl.enable(glow::SCISSOR_TEST); gl.scissor(s[0], s[1], s[2], s[3]);
                }
                match pass {
                    Pass::Region { union, draw } => {
                        gl.stencil_mask(1); gl.clear_stencil(0); gl.clear(glow::STENCIL_BUFFER_BIT);
                        if let Some(points) = &clip.polygon {
                            crate::stencil::write_polygon(gl, self.progs.mask, self.progs.mask_vao, self.progs.mask_vbo, points, view);
                        } else {
                            gl.enable(glow::STENCIL_TEST);
                        }
                        let (func, reference, mask, write, op) = region_stencil(clip.polygon.is_some(), union);
                        gl.stencil_func(func, reference, mask); gl.stencil_mask(write);
                        gl.stencil_op(glow::KEEP, glow::KEEP, op);
                        gl.color_mask(draw, draw, draw, draw);
                    }
                    Pass::Outside => {
                        gl.enable(glow::STENCIL_TEST); gl.stencil_mask(0);
                        gl.stencil_func(glow::EQUAL, 0, 2); gl.stencil_op(glow::KEEP, glow::KEEP, glow::KEEP);
                    }
                    Pass::Legacy => unreachable!(),
                }
            }
            let fp = if fusion { self.progs.final_fusion } else { self.progs.final_overlay };
            gl.use_program(Some(fp));
            gl.active_texture(glow::TEXTURE0);
            gl.bind_texture(glow::TEXTURE_2D, Some(input));
            let l = self.uloc(gl, fp, "u_input");
            gl.uniform_1_i32(l.as_ref(), 0);
            gl.bind_vertex_array(Some(self.vao));
            gl.draw_arrays(glow::TRIANGLES, 0, 3);
            gl.bind_texture(glow::TEXTURE_2D, None);
            gl.bind_vertex_array(None);
            gl.use_program(None);
            if clipped {
                crate::stencil::restore(gl, scissor_box);
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn union_marks_polygon_and_rectangle_without_losing_working_bit() {
        assert_eq!(region_stencil(true, true), (glow::EQUAL, 3, 1, 2, glow::REPLACE));
        assert_eq!(region_stencil(false, true), (glow::ALWAYS, 2, 255, 2, glow::REPLACE));
        assert_eq!(region_stencil(true, false), (glow::EQUAL, 1, 1, 0, glow::KEEP));
    }
}
