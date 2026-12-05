-- KEYS[1] = room:{id}:presence
-- KEYS[2] = rooms
--
-- ARGV[1] = room_id
-- ARGV[2] = user
-- ARGV[3] = channel (room:{id}:events)

if not redis.call("ZSCORE", KEYS[2], ARGV[1]) then
    return "NOT_FOUND"
end

local t = redis.call("TIME")
local now = tonumber(t[1]) + (tonumber(t[2]) / 1000000)

local added = redis.call("ZADD", KEYS[1], now, ARGV[2])
if added == 1 then
    local event_json = cjson.encode({
        type = "presence",
        seq = cjson.null,
        data = {
            user = ARGV[2],
            status = "online"
        }
    })
    redis.call("PUBLISH", ARGV[3], event_json)
end

return "OK"