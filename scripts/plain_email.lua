-- Pandoc Lua filter to format Markdown as clean plaintext email:
--   - *bold*, _italic_, `code`
--   - Setext headings (=== for H1, --- for H2+)
--   - Numbered reference links [1] collected at the bottom (above any --  signature); <url> and <email> kept
--   - Blockquotes prefixed with > / >>
--   - Tables and lists rendered cleanly by pandoc's plain writer (unwrapped)

local refs = {}
local ref_index = {}

local function wrap_inlines(inlines, left, right)
  local out = pandoc.List({ pandoc.Str(left) })
  out:extend(inlines)
  out:insert(pandoc.Str(right))
  return out
end

local function add_ref(url)
  local idx = ref_index[url]
  if not idx then
    idx = #refs + 1
    refs[idx] = url
    ref_index[url] = idx
  end
  return idx
end

local inline_and_block = {
  Strong = function(el)
    return wrap_inlines(el.content, '*', '*')
  end,

  Emph = function(el)
    return wrap_inlines(el.content, '_', '_')
  end,

  Code = function(el)
    return pandoc.Str('`' .. el.text .. '`')
  end,

  Link = function(el)
    local target = el.target or ''
    if target == '' then
      return el.content
    end
    local label = pandoc.utils.stringify(el.content)
    if target == 'mailto:' .. label then
      return pandoc.List({ pandoc.Str('<' .. label .. '>') })
    end
    if label == target then
      return pandoc.List({ pandoc.Str('<' .. target .. '>') })
    end
    local idx = add_ref(target)
    local out = pandoc.List(el.content)
    out:insert(pandoc.Space())
    out:insert(pandoc.Str('[' .. idx .. ']'))
    return out
  end,

  Header = function(el)
    local text = pandoc.utils.stringify(el.content)
    local len = (utf8 and utf8.len(text)) or #text
    if len < 3 then
      len = 3
    end
    local ch = (el.level == 1) and '=' or '-'
    local out = pandoc.List(el.content)
    out:insert(pandoc.LineBreak())
    out:insert(pandoc.Str(string.rep(ch, len)))
    return pandoc.Para(out)
  end,

  BlockQuote = function(el)
    local rendered = pandoc.write(
      pandoc.Pandoc(el.content),
      'plain',
      pandoc.WriterOptions({ wrap_text = 'wrap-none' })
    ):gsub('\n+$', '')
    local inlines = pandoc.List()
    local first = true
    for line in (rendered .. '\n'):gmatch('(.-)\n') do
      if not first then
        inlines:insert(pandoc.LineBreak())
      end
      first = false
      if line == '' then
        inlines:insert(pandoc.Str('>'))
      elseif line:sub(1, 1) == '>' then
        inlines:insert(pandoc.Str('>' .. line))
      else
        inlines:insert(pandoc.Str('> ' .. line))
      end
    end
    return pandoc.Para(inlines)
  end,
}

local function is_sig_start(block)
  if block.t ~= 'Para' or #block.content == 0 then
    return false
  end
  local first = block.content[1]
  if first.t ~= 'Str' then
    return false
  end
  if not (first.text == '--' or first.text == '–'
          or first.text:match('^EMAILSIGSEPTOKENX*$')) then
    return false
  end
  if #block.content == 1 then
    return true
  end
  local second = block.content[2]
  return second.t == 'LineBreak' or second.t == 'SoftBreak'
end

local append_refs = {
  Pandoc = function(doc)
    if #refs == 0 then
      return doc
    end
    local inlines = pandoc.List()
    for i, url in ipairs(refs) do
      if i > 1 then
        inlines:insert(pandoc.LineBreak())
      end
      inlines:insert(pandoc.Str('[' .. i .. ']: ' .. url))
    end
    local ref_para = pandoc.Para(inlines)
    local sig_idx = nil
    for i = #doc.blocks, 1, -1 do
      if is_sig_start(doc.blocks[i]) then
        sig_idx = i
        break
      end
    end
    if sig_idx then
      doc.blocks:insert(sig_idx, ref_para)
    else
      doc.blocks:insert(ref_para)
    end
    return doc
  end,
}

return { inline_and_block, append_refs }
