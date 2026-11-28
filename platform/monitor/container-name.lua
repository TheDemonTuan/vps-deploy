-- Docker's json-file log has only the container id (in its path): name it from the container's
-- config.v2.json, once per id (a recreated container gets a new id).
local names = {}

function container_name(tag, timestamp, record)
  local id = string.match(record.path or "", "/containers/(%x+)/")
  record.path = nil
  if id then
    local name = names[id]
    if not name then
      name = string.sub(id, 1, 12)
      local f = io.open("/var/lib/docker/containers/" .. id .. "/config.v2.json", "r")
      if f then
        name = string.match(f:read("*a"), '"Name":"/([^"]+)"') or name
        f:close()
      end
      names[id] = name
    end
    record.container = name
  end
  if record.log then
    record.log = string.gsub(record.log, "\n$", "")
  end
  return 2, timestamp, record
end
