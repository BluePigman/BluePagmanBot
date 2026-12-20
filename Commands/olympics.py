import random, requests, time, pycountry
from Utils.utils import check_cooldown, fetch_cmd_data, proxy_request


def reply_with_olympics(self, message):
    cmd = fetch_cmd_data(self, message)
    if not check_cooldown(cmd.state, cmd.nick, cmd.cooldown): 
        return
    
    # link = 

    # headers = {
    #     "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
    #     "accept-language": "en,en-US;q=0.9",
    #     "cache-control": "max-age=0",
    #     "priority": "u=0, i",
    #     "sec-ch-ua": '"Not(A:Brand";v="8", "Chromium";v="144", "Google Chrome";v="144"',
    #     "sec-ch-ua-mobile": "?0",
    #     "sec-ch-ua-platform": "Windows",
    #     "sec-fetch-dest": "document",
    #     "sec-fetch-mode": "navigate",
    #     "sec-fetch-site": "none",
    #     "sec-fetch-user": "?1",
    #     "upgrade-insecure-requests": "1",
    #     "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/144.0.0.0 Safari/537.36"
    # }

    # try:
    #     response = proxy_request("GET", link, headers=headers)
    #     data = response.json()
    # except (requests.RequestException, ValueError) as exc:
    #     self.send_privmsg(cmd.channel, f"Could not fetch medal data: {exc}")
    #     return

    # use data
    pass


def format_country_medals(country_data):
    # Format medal data for a country into a readable string.
    # f"{flag} {country_name} has {golds} gold, {silvers} silver, and {bronzes} bronze medals, for a total of {total}. Their overall rank is {rank}."
    pass

def get_flag_from_name(name):
    # Get the flag emoji for a country name using pycountry
    try:
        matches = pycountry.countries.search_fuzzy(name)
        if matches:
            return country_code_to_flag(matches[0].alpha_2)
    except (LookupError, AttributeError):
        pass
    return ""


def country_code_to_flag(country_code):
    country_code = country_code.upper()
    flag = ''.join(chr(0x1F1E6 + ord(char) - ord('A')) for char in country_code)
    return flag