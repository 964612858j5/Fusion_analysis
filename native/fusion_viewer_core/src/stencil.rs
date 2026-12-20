//! The ROI polygon as a stencil (`Step1GpuLayer._write_polygon_stencil`):
//! a triangle fan over the polygon's points with GL_INVERT on the low
//! stencil bit leaves bit 0 set exactly inside it -- the even-odd rule,
//! concave or not, either winding. The colour mask is off while it is
//! drawn; afterwards only pixels with bit 0 pass. `restore` hands every
//! clip state back as `_restore_clip_state` does, and the scissor box too.

use glow::HasContext;

/// Stamp `points` (level-0 world x, y) for the view `view` (x0, x1, y0, y1)
/// into the bound framebuffer's stencil, then test against it.
pub unsafe fn write_polygon(gl: &glow::Context, program: glow::Program, vao: glow::VertexArray,
                            vbo: glow::Buffer, points: &[[f32; 2]], view: [f32; 4]) {
    let data: Vec<u8> = points.iter().flat_map(|p| p.iter().flat_map(|v| v.to_ne_bytes())).collect();
    unsafe {
        gl.bind_buffer(glow::ARRAY_BUFFER, Some(vbo));
        gl.buffer_data_u8_slice(glow::ARRAY_BUFFER, &data, glow::DYNAMIC_DRAW);
        gl.bind_buffer(glow::ARRAY_BUFFER, None);
        gl.enable(glow::STENCIL_TEST);
        gl.stencil_mask(0x01);
        gl.stencil_func(glow::ALWAYS, 0, 0x01);
        gl.stencil_op(glow::KEEP, glow::KEEP, glow::INVERT);
        gl.color_mask(false, false, false, false);
        gl.disable(glow::BLEND);
        gl.use_program(Some(program));
        let l = gl.get_uniform_location(program, "u_view_rect");
        gl.uniform_4_f32(l.as_ref(), view[0], view[1], view[2], view[3]);
        gl.bind_vertex_array(Some(vao));
        gl.draw_arrays(glow::TRIANGLE_FAN, 0, points.len() as i32);
        gl.bind_vertex_array(None);
        gl.use_program(None);
        gl.color_mask(true, true, true, true);
        gl.stencil_mask(0x00);
        gl.stencil_func(glow::EQUAL, 0x01, 0x01);
        gl.stencil_op(glow::KEEP, glow::KEEP, glow::KEEP);
    }
}

/// Every clip state back to the GL default (all-ones stencil masks, as a
/// fresh context has them; `scissor_box` as it was before the clip).
pub unsafe fn restore(gl: &glow::Context, scissor_box: [i32; 4]) {
    unsafe {
        gl.disable(glow::SCISSOR_TEST);
        gl.scissor(scissor_box[0], scissor_box[1], scissor_box[2], scissor_box[3]);
        gl.disable(glow::STENCIL_TEST);
        gl.stencil_mask(!0);
        gl.stencil_func(glow::ALWAYS, 0, !0);
        gl.stencil_op(glow::KEEP, glow::KEEP, glow::KEEP);
        gl.color_mask(true, true, true, true);
    }
}

/// The clip and blend state around a complete regional composition.
pub struct State {
    scissor: [i32; 4], enabled: [bool; 3], color: [i32; 4],
    front: [i32; 7], back: [i32; 7],
}

impl State {
    pub unsafe fn capture(gl: &glow::Context) -> Self {
        unsafe {
            let mut scissor = [0; 4]; let mut color = [0; 4];
            gl.get_parameter_i32_slice(glow::SCISSOR_BOX, &mut scissor);
            gl.get_parameter_i32_slice(glow::COLOR_WRITEMASK, &mut color);
            let get = |names: [u32; 7]| names.map(|n| gl.get_parameter_i32(n));
            State { scissor, color, enabled: [gl.is_enabled(glow::SCISSOR_TEST), gl.is_enabled(glow::STENCIL_TEST), gl.is_enabled(glow::BLEND)],
                front: get([glow::STENCIL_WRITEMASK, glow::STENCIL_FUNC, glow::STENCIL_REF, glow::STENCIL_VALUE_MASK, glow::STENCIL_FAIL, glow::STENCIL_PASS_DEPTH_FAIL, glow::STENCIL_PASS_DEPTH_PASS]),
                back: get([glow::STENCIL_BACK_WRITEMASK, glow::STENCIL_BACK_FUNC, glow::STENCIL_BACK_REF, glow::STENCIL_BACK_VALUE_MASK, glow::STENCIL_BACK_FAIL, glow::STENCIL_BACK_PASS_DEPTH_FAIL, glow::STENCIL_BACK_PASS_DEPTH_PASS]) }
        }
    }
    pub unsafe fn restore(&self, gl: &glow::Context) {
        unsafe {
            for (cap, enabled) in [glow::SCISSOR_TEST, glow::STENCIL_TEST, glow::BLEND].into_iter().zip(self.enabled) {
                if enabled { gl.enable(cap) } else { gl.disable(cap) }
            }
            gl.scissor(self.scissor[0], self.scissor[1], self.scissor[2], self.scissor[3]);
            gl.color_mask(self.color[0] != 0, self.color[1] != 0, self.color[2] != 0, self.color[3] != 0);
            for (face, s) in [(glow::FRONT, self.front), (glow::BACK, self.back)] {
                gl.stencil_mask_separate(face, s[0] as u32);
                gl.stencil_func_separate(face, s[1] as u32, s[2], s[3] as u32);
                gl.stencil_op_separate(face, s[4] as u32, s[5] as u32, s[6] as u32);
            }
        }
    }
}
