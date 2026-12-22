/* Seven small original glyphs for the panel labels and local keyboard. */
static const lv_font_t *panel_font(const lv_font_t *base)
{
    static lv_font_t fonts[8], extra;
    static const lv_font_t *sources[8];
    size_t slot=0;
    for (; slot<8 && sources[slot]; slot++)
        if (sources[slot]==base) return &fonts[slot];
    if (slot==8) return base;
    static const char *const strokes[] = {
        "010100000001110100011000111111100011000110001",
        "010100000001110100011000110001100011000101110",
        "010100000010001100011000110001100011000101110",
        "011001001010010101001001010001100011000110110",
        "000000101000000000000111000001011111000101111",
        "000000101000000000000111010001100011000101110",
        "000000101000000000001000110001100011001101101"
    };
    static const uint16_t points[] = {0,18,24,27,32,50,56};
    static const lv_font_fmt_txt_cmap_t map = {
        .range_start=196, .range_length=57, .glyph_id_start=1, .unicode_list=points,
        .list_length=7, .type=LV_FONT_FMT_TXT_CMAP_SPARSE_TINY
    };
    static lv_font_fmt_txt_glyph_dsc_t glyphs[8];
    static uint8_t bits[7*27];
    static const lv_font_fmt_txt_dsc_t data = {
        .glyph_bitmap=bits, .glyph_dsc=glyphs, .cmaps=&map, .cmap_num=1, .bpp=1
    };
    for (int i=0;i<7;i++) {
        glyphs[i+1]=(lv_font_fmt_txt_glyph_dsc_t){
            .bitmap_index=27*i, .adv_w=14*16, .box_w=12, .box_h=18, .ofs_x=1
        };
        for (int j=0;j<216;j++)
            if (j%12<10 && strokes[i][j/24*5+(j%12)/2]=='1')
                bits[i*27+j/8] |= 128u>>(j%8);
    }
    extra=(lv_font_t){.get_glyph_dsc=lv_font_get_glyph_dsc_fmt_txt,
        .get_glyph_bitmap=lv_font_get_bitmap_fmt_txt,.line_height=27,.base_line=5,.dsc=&data};
    sources[slot]=base;
    fonts[slot]=*base;
    fonts[slot].fallback=&extra;
    return &fonts[slot];
}
